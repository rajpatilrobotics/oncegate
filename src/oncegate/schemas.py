"""Version 1 API enums and Pydantic contract models."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from .canonical import canonical_bytes

type JsonObject = dict[str, JsonValue]

Scope = Annotated[
    StrictStr,
    Field(min_length=3, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$"),
]
IdempotencyKey = Annotated[
    StrictStr,
    Field(min_length=3, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$"),
]
Action = Annotated[StrictStr, Field(min_length=1, max_length=100)]
OwnerId = Annotated[StrictStr, Field(min_length=1, max_length=100)]
OperationId = Annotated[
    StrictStr,
    Field(min_length=4, max_length=64, pattern=r"^op_[A-Za-z0-9_-]+$"),
]
Fingerprint = Annotated[StrictStr, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
ExecutionToken = Annotated[
    StrictStr,
    Field(min_length=5, max_length=256, pattern=r"^ogt_[A-Za-z0-9_-]+$"),
]


class OperationState(StrEnum):
    """Durable operation states."""

    CLAIMED = "CLAIMED"
    RELEASED = "RELEASED"
    SUCCEEDED = "SUCCEEDED"
    AMBIGUOUS = "AMBIGUOUS"


class AttemptStatus(StrEnum):
    """Durable attempt states."""

    ACTIVE = "ACTIVE"
    EXPIRED = "EXPIRED"
    RESOLVED = "RESOLVED"


class ResolutionOutcome(StrEnum):
    """Outcomes an execution-token holder may record."""

    SUCCEEDED = "SUCCEEDED"
    NOT_EXECUTED = "NOT_EXECUTED"
    UNKNOWN = "UNKNOWN"


class Decision(StrEnum):
    """The complete claim decision set."""

    EXECUTE = "EXECUTE"
    IN_PROGRESS = "IN_PROGRESS"
    REPLAY = "REPLAY"
    CONFLICT = "CONFLICT"
    AMBIGUOUS = "AMBIGUOUS"


class SafeNextAction(StrEnum):
    """Non-authorizing guidance returned by resolution and inspection."""

    WAIT = "WAIT"
    CLAIM_AGAIN = "CLAIM_AGAIN"
    USE_STORED_RESULT = "USE_STORED_RESULT"
    RECONCILE = "RECONCILE"


class ContractModel(BaseModel):
    """Shared API behavior: unknown fields are always rejected."""

    model_config = ConfigDict(extra="forbid")


class ErrorDetail(ContractModel):
    """One sanitized, stable public error."""

    code: Annotated[StrictStr, Field(min_length=1)]
    message: Annotated[StrictStr, Field(min_length=1)]
    retryable: StrictBool


class ErrorResponse(ContractModel):
    """The sole public HTTP error envelope."""

    error: ErrorDetail


def _validate_printable(value: str, *, field_name: str) -> str:
    if not value.isprintable():
        raise ValueError(f"{field_name} must contain only printable characters.")
    if value != value.strip():
        raise ValueError(f"{field_name} must not have leading or trailing whitespace.")
    return value


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamps must include a UTC offset.")
    return value.astimezone(UTC)


def _expected_safe_next_action(state: OperationState) -> SafeNextAction:
    return {
        OperationState.CLAIMED: SafeNextAction.WAIT,
        OperationState.RELEASED: SafeNextAction.CLAIM_AGAIN,
        OperationState.SUCCEEDED: SafeNextAction.USE_STORED_RESULT,
        OperationState.AMBIGUOUS: SafeNextAction.RECONCILE,
    }[state]


class ClaimRequest(ContractModel):
    """A stable business operation claim."""

    scope: Scope
    idempotency_key: IdempotencyKey
    action: Action
    intent: JsonObject
    owner_id: OwnerId | None = None
    lease_seconds: Annotated[StrictInt, Field(ge=5, le=300)] = 60

    @field_validator("action")
    @classmethod
    def validate_action(cls, value: str) -> str:
        return _validate_printable(value, field_name="action")

    @field_validator("owner_id")
    @classmethod
    def validate_owner_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_printable(value, field_name="owner_id")

    @field_validator("intent")
    @classmethod
    def validate_intent(cls, value: JsonObject) -> JsonObject:
        canonical_bytes(value)
        return value


class ClaimResponse(ContractModel):
    """Stable response shape for every claim domain decision."""

    operation_id: OperationId
    decision: Decision
    state: OperationState
    attempt: Annotated[StrictInt, Field(ge=1)]
    fingerprint: Fingerprint
    execution_token: ExecutionToken | None = None
    lease_expires_at: datetime | None = None
    result: JsonObject | None = None
    instruction: Annotated[StrictStr, Field(min_length=1)]

    @field_validator("lease_expires_at")
    @classmethod
    def normalize_lease_expiry(cls, value: datetime | None) -> datetime | None:
        return _as_utc(value)

    @model_validator(mode="after")
    def validate_decision_shape(self) -> ClaimResponse:
        if self.decision is Decision.EXECUTE:
            if self.execution_token is None or self.lease_expires_at is None:
                raise ValueError("EXECUTE requires an execution token and lease expiry.")
        elif self.execution_token is not None:
            raise ValueError("Only EXECUTE may include an execution token.")

        if self.decision is Decision.IN_PROGRESS and self.lease_expires_at is None:
            raise ValueError("IN_PROGRESS requires a lease expiry.")
        if self.decision is Decision.REPLAY:
            if self.result is None:
                raise ValueError("REPLAY requires a stored result.")
        elif self.result is not None:
            raise ValueError("Only REPLAY may include a claim result.")
        return self


class ResolveRequest(ContractModel):
    """The caller's known outcome for one authorized attempt."""

    outcome: ResolutionOutcome
    result: JsonObject

    @field_validator("result")
    @classmethod
    def validate_result(cls, value: JsonObject) -> JsonObject:
        canonical_bytes(value)
        return value


class ResolveResponse(ContractModel):
    """Durable resolution state and safe follow-up guidance."""

    operation_id: OperationId
    state: OperationState
    attempt: Annotated[StrictInt, Field(ge=1)]
    safe_next_action: SafeNextAction
    result: JsonObject
    instruction: Annotated[StrictStr, Field(min_length=1)]

    @model_validator(mode="after")
    def validate_safe_next_action(self) -> ResolveResponse:
        if self.safe_next_action is not _expected_safe_next_action(self.state):
            raise ValueError("safe_next_action does not match the durable state.")
        return self


class OperationResponse(ContractModel):
    """Inspection response; this model never contains an execution token."""

    operation_id: OperationId
    scope: Scope
    idempotency_key: IdempotencyKey
    action: Action
    state: OperationState
    attempt: Annotated[StrictInt, Field(ge=1)]
    fingerprint: Fingerprint
    lease_expires_at: datetime | None = None
    result: JsonObject | None = None
    safe_next_action: SafeNextAction

    @field_validator("lease_expires_at")
    @classmethod
    def normalize_lease_expiry(cls, value: datetime | None) -> datetime | None:
        return _as_utc(value)

    @model_validator(mode="after")
    def validate_state_shape(self) -> OperationResponse:
        if self.safe_next_action is not _expected_safe_next_action(self.state):
            raise ValueError("safe_next_action does not match the durable state.")
        if self.state is OperationState.SUCCEEDED:
            if self.result is None:
                raise ValueError("SUCCEEDED requires a stored result.")
        elif self.result is not None:
            raise ValueError("Only SUCCEEDED may expose an inspection result.")
        return self


class HealthResponse(ContractModel):
    """Database-independent function liveness response."""

    status: Literal["ok"] = "ok"
    version: StrictStr


class ReadinessResponse(ContractModel):
    """Database readiness response returned after a successful probe."""

    status: Literal["ok"] = "ok"
    database: Literal["reachable"] = "reachable"
    version: StrictStr


class ManifestResponse(ContractModel):
    """Small discovery document returned at the service root."""

    service: Literal["OnceGate"] = "OnceGate"
    version: StrictStr
    description: StrictStr
    guarantee: StrictStr
    docs_url: StrictStr
    openapi_url: StrictStr
    skill_url: StrictStr
    health_url: StrictStr
    readiness_url: StrictStr
