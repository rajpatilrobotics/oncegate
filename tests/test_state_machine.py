"""Durable state-machine and token-history tests."""

from __future__ import annotations

import logging
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NoReturn

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import src.oncegate.service as service_module
from src.oncegate.models import Attempt, Operation


async def test_not_executed_releases_and_creates_attempt_two(
    client: AsyncClient, claim_payload: dict[str, object]
) -> None:
    first = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    released = await client.post(
        f"/v1/operations/{first['operation_id']}/resolve",
        headers={"X-Execution-Token": first["execution_token"]},
        json={"outcome": "NOT_EXECUTED", "result": {"reason": "rejected"}},
    )
    assert released.status_code == 200
    assert released.json()["state"] == "RELEASED"
    assert released.json()["safe_next_action"] == "CLAIM_AGAIN"

    second = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    assert second["decision"] == "EXECUTE"
    assert second["attempt"] == 2
    assert second["execution_token"] != first["execution_token"]

    old_retry = await client.post(
        f"/v1/operations/{first['operation_id']}/resolve",
        headers={"X-Execution-Token": first["execution_token"]},
        json={"outcome": "NOT_EXECUTED", "result": {"reason": "rejected"}},
    )
    assert old_retry.status_code == 200
    assert old_retry.json()["attempt"] == 1


async def test_unknown_is_ambiguous_and_cannot_be_overwritten(
    client: AsyncClient, claim_payload: dict[str, object]
) -> None:
    first = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    unknown = await client.post(
        f"/v1/operations/{first['operation_id']}/resolve",
        headers={"X-Execution-Token": first["execution_token"]},
        json={"outcome": "UNKNOWN", "result": {"reason": "connection lost"}},
    )
    assert unknown.status_code == 200
    assert unknown.json()["state"] == "AMBIGUOUS"

    retry = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    assert retry["decision"] == "AMBIGUOUS"
    assert retry["execution_token"] is None

    overwrite = await client.post(
        f"/v1/operations/{first['operation_id']}/resolve",
        headers={"X-Execution-Token": first["execution_token"]},
        json={"outcome": "SUCCEEDED", "result": {"provider_reference": "late"}},
    )
    assert overwrite.status_code == 409


async def test_expiry_materializes_ambiguity_and_late_success_is_accepted(
    client: AsyncClient,
    claim_payload: dict[str, object],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    async with session_factory.begin() as session:
        await session.execute(
            update(Attempt)
            .where(
                Attempt.operation_id == first["operation_id"],
                Attempt.attempt_number == 1,
            )
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )

    inspection = await client.get(f"/v1/operations/{first['operation_id']}")
    assert inspection.status_code == 200
    assert inspection.headers["cache-control"] == "no-store"
    assert inspection.json()["state"] == "AMBIGUOUS"
    assert inspection.json()["safe_next_action"] == "RECONCILE"

    retry_response = await client.post("/v1/operations/claim", json=claim_payload)
    assert retry_response.headers["cache-control"] == "no-store"
    retry = retry_response.json()
    assert retry["decision"] == "AMBIGUOUS"

    late = await client.post(
        f"/v1/operations/{first['operation_id']}/resolve",
        headers={"X-Execution-Token": first["execution_token"]},
        json={"outcome": "SUCCEEDED", "result": {"provider_reference": "late_ok"}},
    )
    assert late.status_code == 200

    replay = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    assert replay["decision"] == "REPLAY"
    assert replay["result"] == {"provider_reference": "late_ok"}


async def test_token_is_hashed_and_active_retry_does_not_change_owner_or_lease(
    client: AsyncClient,
    claim_payload: dict[str, object],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    changed = dict(claim_payload)
    changed["owner_id"] = "other-agent"
    changed["lease_seconds"] = 300
    retry = (await client.post("/v1/operations/claim", json=changed)).json()
    assert retry["decision"] == "IN_PROGRESS"
    assert retry["lease_expires_at"] == first["lease_expires_at"]

    async with session_factory() as session:
        attempt = await session.scalar(
            select(Attempt).where(Attempt.operation_id == first["operation_id"])
        )
        operation = await session.scalar(
            select(Operation).where(Operation.id == first["operation_id"])
        )
    assert attempt is not None and operation is not None
    assert attempt.owner_id == "billing-agent"
    assert isinstance(attempt.token_hash, bytes)
    assert len(attempt.token_hash) == 32
    assert first["execution_token"].encode() not in attempt.token_hash


@pytest.mark.parametrize(
    ("outcome", "expected_state"),
    [
        (None, "CLAIMED"),
        ("SUCCEEDED", "SUCCEEDED"),
        ("NOT_EXECUTED", "RELEASED"),
        ("UNKNOWN", "AMBIGUOUS"),
    ],
)
async def test_changed_fingerprint_wins_in_every_durable_state(
    client: AsyncClient,
    claim_payload: dict[str, object],
    outcome: str | None,
    expected_state: str,
) -> None:
    first = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    if outcome is not None:
        result = (
            {"provider_reference": "finished"}
            if outcome == "SUCCEEDED"
            else {"reason": outcome.lower()}
        )
        resolved = await client.post(
            f"/v1/operations/{first['operation_id']}/resolve",
            headers={"X-Execution-Token": first["execution_token"]},
            json={"outcome": outcome, "result": result},
        )
        assert resolved.status_code == 200

    changed = deepcopy(claim_payload)
    changed["action"] = "different_action"
    conflict = await client.post("/v1/operations/claim", json=changed)

    assert conflict.status_code == 200
    assert conflict.json()["decision"] == "CONFLICT"
    assert conflict.json()["state"] == expected_state
    inspection = await client.get(f"/v1/operations/{first['operation_id']}")
    assert inspection.json()["state"] == expected_state


@pytest.mark.parametrize(
    ("outcome", "expected_state", "next_decision"),
    [
        ("NOT_EXECUTED", "RELEASED", "EXECUTE"),
        ("UNKNOWN", "AMBIGUOUS", "AMBIGUOUS"),
    ],
)
async def test_expired_attempt_accepts_other_late_resolutions(
    client: AsyncClient,
    claim_payload: dict[str, object],
    session_factory: async_sessionmaker[AsyncSession],
    outcome: str,
    expected_state: str,
    next_decision: str,
) -> None:
    first = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    async with session_factory.begin() as session:
        await session.execute(
            update(Attempt)
            .where(Attempt.operation_id == first["operation_id"])
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )

    materialized = await client.post("/v1/operations/claim", json=claim_payload)
    assert materialized.json()["decision"] == "AMBIGUOUS"

    late = await client.post(
        f"/v1/operations/{first['operation_id']}/resolve",
        headers={"X-Execution-Token": first["execution_token"]},
        json={"outcome": outcome, "result": {"reason": f"late-{outcome.lower()}"}},
    )
    assert late.status_code == 200
    assert late.json()["state"] == expected_state

    retry = await client.post("/v1/operations/claim", json=claim_payload)
    assert retry.json()["decision"] == next_decision
    if outcome == "NOT_EXECUTED":
        assert retry.json()["attempt"] == 2


async def test_wrong_operation_random_and_stale_tokens_fail_closed(
    client: AsyncClient, claim_payload: dict[str, object]
) -> None:
    first = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    released_payload = {"outcome": "NOT_EXECUTED", "result": {"reason": "not accepted"}}
    released = await client.post(
        f"/v1/operations/{first['operation_id']}/resolve",
        headers={"X-Execution-Token": first["execution_token"]},
        json=released_payload,
    )
    assert released.status_code == 200
    second_attempt = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    assert second_attempt["attempt"] == 2

    other_payload = deepcopy(claim_payload)
    other_payload["idempotency_key"] = "send-invoice:INV-OTHER"
    other = (await client.post("/v1/operations/claim", json=other_payload)).json()

    wrong_operation = await client.post(
        f"/v1/operations/{other['operation_id']}/resolve",
        headers={"X-Execution-Token": first["execution_token"]},
        json={"outcome": "UNKNOWN", "result": {"reason": "wrong operation"}},
    )
    assert wrong_operation.status_code == 403
    assert wrong_operation.json()["error"]["code"] == "INVALID_EXECUTION_TOKEN"

    synthetic_random_token = "ogt_" + ("r" * 32)
    random_token = await client.post(
        f"/v1/operations/{other['operation_id']}/resolve",
        headers={"X-Execution-Token": synthetic_random_token},
        json={"outcome": "UNKNOWN", "result": {"reason": "random token"}},
    )
    assert random_token.status_code == 403

    stale_contradiction = await client.post(
        f"/v1/operations/{first['operation_id']}/resolve",
        headers={"X-Execution-Token": first["execution_token"]},
        json={"outcome": "UNKNOWN", "result": {"reason": "changed"}},
    )
    assert stale_contradiction.status_code == 409


async def test_failed_attempt_creation_rolls_back_operation(
    client: AsyncClient,
    claim_payload: dict[str, object],
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail_attempt_creation(*_args: object, **_kwargs: object) -> NoReturn:
        raise RuntimeError("simulated failure after operation insert")

    monkeypatch.setattr(service_module, "_create_attempt", fail_attempt_creation)
    response = await client.post("/v1/operations/claim", json=claim_payload)
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"

    async with session_factory() as session:
        operation_count = await session.scalar(select(func.count()).select_from(Operation))
        attempt_count = await session.scalar(select(func.count()).select_from(Attempt))
    assert operation_count == 0
    assert attempt_count == 0


async def test_raw_execution_token_is_absent_from_database_logs_and_files(
    client: AsyncClient,
    claim_payload: dict[str, object],
    session_factory: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    first = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    token = first["execution_token"]
    assert isinstance(token, str)
    await client.get(f"/v1/operations/{first['operation_id']}")

    async with session_factory() as session:
        stored = (
            await session.execute(
                text(
                    "SELECT operation_id, attempt_number, owner_id, "
                    "encode(token_hash, 'hex') AS token_digest FROM attempts"
                )
            )
        ).one()
    assert token not in repr(stored)
    assert token not in caplog.text

    roots = [
        Path("src"),
        Path("tests"),
        Path("scripts"),
        Path("migrations"),
        Path("docs"),
        Path("public"),
    ]
    files = [path for root in roots for path in root.rglob("*") if path.is_file()]
    files.extend(
        Path(name)
        for name in (
            "README.md",
            "TASKS.md",
            "SKILL.md",
            "SKILL.template.md",
            "app.py",
            "pyproject.toml",
            "vercel.json",
        )
    )
    assert all(token.encode("utf-8") not in path.read_bytes() for path in files)
