"""Transactional OnceGate claim, resolution, and inspection state machine."""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from .canonical import intent_fingerprint, resolution_fingerprint
from .db import apply_transaction_timeouts, database_clock
from .errors import OnceGateError
from .models import Attempt, Operation
from .schemas import (
    AttemptStatus,
    ClaimRequest,
    ClaimResponse,
    Decision,
    OperationResponse,
    OperationState,
    ResolutionOutcome,
    ResolveRequest,
    ResolveResponse,
    SafeNextAction,
)

_CLAIM_INSTRUCTIONS: dict[Decision, str] = {
    Decision.EXECUTE: "Perform the external action once, then resolve this attempt.",
    Decision.IN_PROGRESS: "Do not execute. Inspect the operation or wait for resolution.",
    Decision.REPLAY: "Do not execute. Use the stored result.",
    Decision.CONFLICT: "Do not execute. This key is already bound to different intent.",
    Decision.AMBIGUOUS: ("Do not execute. Reconcile the external outcome or request human help."),
}

_RESOLUTION_INSTRUCTIONS: dict[ResolutionOutcome, str] = {
    ResolutionOutcome.SUCCEEDED: (
        "The operation is complete. Future matching claims will replay this result."
    ),
    ResolutionOutcome.NOT_EXECUTED: (
        "No external action occurred. A later matching claim may request a new attempt."
    ),
    ResolutionOutcome.UNKNOWN: (
        "The external outcome is unknown. Reconcile it before taking further action."
    ),
}

_EXECUTION_TOKEN_PATTERN = re.compile(r"^ogt_[A-Za-z0-9_-]{1,252}$")


def _domain_error(status: int, code: str, message: str, retryable: bool = False) -> OnceGateError:
    return OnceGateError(
        status_code=status,
        code=code,
        message=message,
        retryable=retryable,
    )


def _internal_error(
    message: str = "The service could not safely complete the request.",
) -> OnceGateError:
    return _domain_error(500, "INTERNAL_ERROR", message, retryable=True)


def _new_operation_id() -> str:
    return f"op_{secrets.token_urlsafe(24)}"


def _new_execution_token() -> str:
    return f"ogt_{secrets.token_urlsafe(32)}"


def _token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def _state(value: OperationState | str) -> OperationState:
    return value if isinstance(value, OperationState) else OperationState(value)


def _attempt_status(value: AttemptStatus | str) -> AttemptStatus:
    return value if isinstance(value, AttemptStatus) else AttemptStatus(value)


def _outcome(value: ResolutionOutcome | str) -> ResolutionOutcome:
    return value if isinstance(value, ResolutionOutcome) else ResolutionOutcome(value)


def _claim_response(
    *,
    operation_id: str,
    decision: Decision,
    state: OperationState,
    attempt: int,
    fingerprint: str,
    execution_token: str | None = None,
    lease_expires_at: datetime | None = None,
    result: dict[str, Any] | None = None,
) -> ClaimResponse:
    return ClaimResponse(
        operation_id=operation_id,
        decision=decision,
        state=state,
        attempt=attempt,
        fingerprint=fingerprint,
        execution_token=execution_token,
        lease_expires_at=lease_expires_at,
        result=result,
        instruction=_CLAIM_INSTRUCTIONS[decision],
    )


def _resolve_response(
    operation_id: str,
    attempt_number: int,
    outcome: ResolutionOutcome,
    result: dict[str, Any],
) -> ResolveResponse:
    mapping: dict[ResolutionOutcome, tuple[OperationState, SafeNextAction]] = {
        ResolutionOutcome.SUCCEEDED: (
            OperationState.SUCCEEDED,
            SafeNextAction.USE_STORED_RESULT,
        ),
        ResolutionOutcome.NOT_EXECUTED: (
            OperationState.RELEASED,
            SafeNextAction.CLAIM_AGAIN,
        ),
        ResolutionOutcome.UNKNOWN: (
            OperationState.AMBIGUOUS,
            SafeNextAction.RECONCILE,
        ),
    }
    state, next_action = mapping[outcome]
    return ResolveResponse(
        operation_id=operation_id,
        state=state,
        attempt=attempt_number,
        safe_next_action=next_action,
        result=result,
        instruction=_RESOLUTION_INSTRUCTIONS[outcome],
    )


async def _locked_current_attempt(session: AsyncSession, operation: Operation) -> Attempt:
    attempt = await session.scalar(
        select(Attempt)
        .where(
            Attempt.operation_id == operation.id,
            Attempt.attempt_number == operation.current_attempt,
        )
        .with_for_update()
    )
    if attempt is None:
        raise _internal_error()
    return attempt


async def _create_attempt(
    session: AsyncSession,
    *,
    operation_id: str,
    attempt_number: int,
    owner_id: str | None,
    lease_seconds: int,
    now: datetime,
) -> tuple[Attempt, str]:
    raw_token = _new_execution_token()
    attempt = Attempt(
        operation_id=operation_id,
        attempt_number=attempt_number,
        owner_id=owner_id,
        token_hash=_token_hash(raw_token),
        status=AttemptStatus.ACTIVE,
        lease_expires_at=now + timedelta(seconds=lease_seconds),
        created_at=now,
    )
    session.add(attempt)
    return attempt, raw_token


async def claim_operation(session: AsyncSession, request: ClaimRequest) -> ClaimResponse:
    """Atomically claim an operation and return the safe domain decision."""

    fingerprint = intent_fingerprint(request.action, request.intent)
    prepared: ClaimResponse | None = None

    async with session.begin():
        await apply_transaction_timeouts(session)
        operation_id = _new_operation_id()
        inserted_id = await session.scalar(
            pg_insert(Operation)
            .values(
                id=operation_id,
                scope=request.scope,
                idempotency_key=request.idempotency_key,
                action=request.action,
                intent_json=request.intent,
                fingerprint=fingerprint,
                state=OperationState.CLAIMED,
                current_attempt=1,
            )
            .on_conflict_do_nothing(index_elements=[Operation.scope, Operation.idempotency_key])
            .returning(Operation.id)
        )

        if inserted_id is not None:
            now = await database_clock(session)
            attempt, raw_token = await _create_attempt(
                session,
                operation_id=operation_id,
                attempt_number=1,
                owner_id=request.owner_id,
                lease_seconds=request.lease_seconds,
                now=now,
            )
            prepared = _claim_response(
                operation_id=operation_id,
                decision=Decision.EXECUTE,
                state=OperationState.CLAIMED,
                attempt=1,
                fingerprint=fingerprint,
                execution_token=raw_token,
                lease_expires_at=attempt.lease_expires_at,
            )
        else:
            operation = await session.scalar(
                select(Operation)
                .where(
                    Operation.scope == request.scope,
                    Operation.idempotency_key == request.idempotency_key,
                )
                .with_for_update()
            )
            if operation is None:
                raise _internal_error()

            operation_state = _state(operation.state)
            if operation.fingerprint != fingerprint:
                prepared = _claim_response(
                    operation_id=operation.id,
                    decision=Decision.CONFLICT,
                    state=operation_state,
                    attempt=operation.current_attempt,
                    fingerprint=operation.fingerprint,
                )
            elif operation_state is OperationState.SUCCEEDED:
                prepared = _claim_response(
                    operation_id=operation.id,
                    decision=Decision.REPLAY,
                    state=operation_state,
                    attempt=operation.current_attempt,
                    fingerprint=operation.fingerprint,
                    result=operation.result_json,
                )
            elif operation_state is OperationState.AMBIGUOUS:
                prepared = _claim_response(
                    operation_id=operation.id,
                    decision=Decision.AMBIGUOUS,
                    state=operation_state,
                    attempt=operation.current_attempt,
                    fingerprint=operation.fingerprint,
                )
            else:
                current_attempt = await _locked_current_attempt(session, operation)
                if operation_state is OperationState.RELEASED:
                    now = await database_clock(session)
                    next_number = operation.current_attempt + 1
                    new_attempt, raw_token = await _create_attempt(
                        session,
                        operation_id=operation.id,
                        attempt_number=next_number,
                        owner_id=request.owner_id,
                        lease_seconds=request.lease_seconds,
                        now=now,
                    )
                    operation.state = OperationState.CLAIMED
                    operation.current_attempt = next_number
                    operation.updated_at = now
                    prepared = _claim_response(
                        operation_id=operation.id,
                        decision=Decision.EXECUTE,
                        state=OperationState.CLAIMED,
                        attempt=next_number,
                        fingerprint=operation.fingerprint,
                        execution_token=raw_token,
                        lease_expires_at=new_attempt.lease_expires_at,
                    )
                elif operation_state is OperationState.CLAIMED:
                    now = await database_clock(session)
                    if current_attempt.lease_expires_at > now:
                        prepared = _claim_response(
                            operation_id=operation.id,
                            decision=Decision.IN_PROGRESS,
                            state=operation_state,
                            attempt=operation.current_attempt,
                            fingerprint=operation.fingerprint,
                            lease_expires_at=current_attempt.lease_expires_at,
                        )
                    else:
                        current_attempt.status = AttemptStatus.EXPIRED
                        operation.state = OperationState.AMBIGUOUS
                        operation.updated_at = now
                        prepared = _claim_response(
                            operation_id=operation.id,
                            decision=Decision.AMBIGUOUS,
                            state=OperationState.AMBIGUOUS,
                            attempt=operation.current_attempt,
                            fingerprint=operation.fingerprint,
                        )
                else:
                    raise _internal_error()

    if prepared is None:
        raise _internal_error()
    return prepared


async def resolve_operation(
    session: AsyncSession,
    operation_id: str,
    execution_token: str | None,
    request: ResolveRequest,
) -> ResolveResponse:
    """Record a token-authorized outcome, idempotently when identical."""

    fingerprint = resolution_fingerprint(request.outcome, request.result)
    prepared: ResolveResponse | None = None

    async with session.begin():
        await apply_transaction_timeouts(session)
        operation = await session.scalar(
            select(Operation).where(Operation.id == operation_id).with_for_update()
        )
        if operation is None:
            raise _domain_error(404, "OPERATION_NOT_FOUND", "The operation was not found.")

        if execution_token is None or _EXECUTION_TOKEN_PATTERN.fullmatch(execution_token) is None:
            raise _domain_error(
                403,
                "INVALID_EXECUTION_TOKEN",
                "The execution token is invalid for this attempt.",
            )

        attempt = await session.scalar(
            select(Attempt)
            .where(
                Attempt.operation_id == operation.id,
                Attempt.token_hash == _token_hash(execution_token),
            )
            .with_for_update()
        )
        if attempt is None:
            raise _domain_error(
                403,
                "INVALID_EXECUTION_TOKEN",
                "The execution token is invalid for this attempt.",
            )

        if _attempt_status(attempt.status) is AttemptStatus.RESOLVED:
            if (
                attempt.resolution_outcome is not None
                and _outcome(attempt.resolution_outcome) is request.outcome
                and attempt.resolution_fingerprint == fingerprint
                and attempt.resolution_json is not None
            ):
                prepared = _resolve_response(
                    operation.id,
                    attempt.attempt_number,
                    request.outcome,
                    attempt.resolution_json,
                )
            else:
                raise _domain_error(
                    409,
                    "CONTRADICTORY_RESOLUTION",
                    ("This attempt has already been resolved with a different outcome or result."),
                )
        else:
            if attempt.attempt_number != operation.current_attempt:
                raise _internal_error()

            now = await database_clock(session)
            attempt.status = AttemptStatus.RESOLVED
            attempt.resolution_outcome = request.outcome
            attempt.resolution_json = request.result
            attempt.resolution_fingerprint = fingerprint
            attempt.resolved_at = now

            if request.outcome is ResolutionOutcome.SUCCEEDED:
                operation.state = OperationState.SUCCEEDED
                operation.result_json = request.result
                operation.completed_at = now
            elif request.outcome is ResolutionOutcome.NOT_EXECUTED:
                operation.state = OperationState.RELEASED
                operation.result_json = None
                operation.completed_at = None
            else:
                operation.state = OperationState.AMBIGUOUS
                operation.result_json = None
                operation.completed_at = None
            operation.updated_at = now
            prepared = _resolve_response(
                operation.id,
                attempt.attempt_number,
                request.outcome,
                request.result,
            )

    if prepared is None:
        raise _internal_error()
    return prepared


async def inspect_operation(session: AsyncSession, operation_id: str) -> OperationResponse:
    """Inspect durable state, materializing lease expiry without granting permission."""

    prepared: OperationResponse | None = None
    async with session.begin():
        await apply_transaction_timeouts(session)
        operation = await session.scalar(
            select(Operation).where(Operation.id == operation_id).with_for_update()
        )
        if operation is None:
            raise _domain_error(404, "OPERATION_NOT_FOUND", "The operation was not found.")

        operation_state = _state(operation.state)
        lease_expires_at: datetime | None = None
        if operation_state is OperationState.CLAIMED:
            attempt = await _locked_current_attempt(session, operation)
            now = await database_clock(session)
            if attempt.lease_expires_at <= now:
                attempt.status = AttemptStatus.EXPIRED
                operation.state = OperationState.AMBIGUOUS
                operation.updated_at = now
                operation_state = OperationState.AMBIGUOUS
            else:
                lease_expires_at = attempt.lease_expires_at

        next_actions: dict[OperationState, SafeNextAction] = {
            OperationState.CLAIMED: SafeNextAction.WAIT,
            OperationState.RELEASED: SafeNextAction.CLAIM_AGAIN,
            OperationState.SUCCEEDED: SafeNextAction.USE_STORED_RESULT,
            OperationState.AMBIGUOUS: SafeNextAction.RECONCILE,
        }
        prepared = OperationResponse(
            operation_id=operation.id,
            scope=operation.scope,
            idempotency_key=operation.idempotency_key,
            action=operation.action,
            state=operation_state,
            attempt=operation.current_attempt,
            fingerprint=operation.fingerprint,
            lease_expires_at=lease_expires_at,
            result=(operation.result_json if operation_state is OperationState.SUCCEEDED else None),
            safe_next_action=next_actions[operation_state],
        )

    if prepared is None:
        raise _internal_error()
    return prepared
