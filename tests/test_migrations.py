"""Migration and durability checks."""

from __future__ import annotations

import importlib

from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import AsyncEngine

import src.oncegate.main as main_module
from src.oncegate.db import reset_engine


async def test_migration_created_tables_constraints_and_indexes(db_engine: AsyncEngine) -> None:
    async with db_engine.connect() as connection:
        tables = await connection.run_sync(lambda sync: inspect(sync).get_table_names())
        operation_uniques = await connection.run_sync(
            lambda sync: inspect(sync).get_unique_constraints("operations")
        )
        attempt_indexes = await connection.run_sync(
            lambda sync: inspect(sync).get_indexes("attempts")
        )
        operation_checks = await connection.run_sync(
            lambda sync: inspect(sync).get_check_constraints("operations")
        )
        attempt_checks = await connection.run_sync(
            lambda sync: inspect(sync).get_check_constraints("attempts")
        )
        attempt_foreign_keys = await connection.run_sync(
            lambda sync: inspect(sync).get_foreign_keys("attempts")
        )

    assert {"alembic_version", "operations", "attempts"}.issubset(set(tables))
    assert any(
        set(item["column_names"]) == {"scope", "idempotency_key"} for item in operation_uniques
    )
    operation_check_names = {item["name"] for item in operation_checks}
    assert {
        "ck_operations_fingerprint_format",
        "ck_operations_state_values",
        "ck_operations_success_result_consistency",
    }.issubset(operation_check_names)

    attempt_check_names = {item["name"] for item in attempt_checks}
    assert {
        "ck_attempts_token_hash_length",
        "ck_attempts_status_values",
        "ck_attempts_resolution_consistency",
    }.issubset(attempt_check_names)
    assert any(
        item["constrained_columns"] == ["operation_id"]
        and item["referred_table"] == "operations"
        and item["referred_columns"] == ["id"]
        for item in attempt_foreign_keys
    )

    token_index = next(item for item in attempt_indexes if item["name"] == "uq_attempts_token_hash")
    assert token_index["unique"] is True
    assert token_index["column_names"] == ["token_hash"]

    active_index = next(
        item for item in attempt_indexes if item["name"] == "uq_attempts_one_active_per_operation"
    )
    assert active_index["unique"] is True
    assert active_index["column_names"] == ["operation_id"]
    active_predicate = str(active_index["dialect_options"]["postgresql_where"])
    assert "status" in active_predicate and "ACTIVE" in active_predicate


def test_alembic_has_no_model_drift(test_database_url: str) -> None:
    del test_database_url
    command.check(Config("alembic.ini"))


async def test_active_and_completed_rows_survive_app_and_engine_recreation(
    db_engine: AsyncEngine,
    claim_payload: dict[str, object],
) -> None:
    # The fixture's separate engine performs the safe test-database truncate.
    # The requests below deliberately use the application's module-scoped
    # engine so disposing and re-importing exercise cold-start persistence.
    del db_engine
    global main_module

    try:
        first_transport = ASGITransport(app=main_module.app, raise_app_exceptions=False)
        async with AsyncClient(transport=first_transport, base_url="http://testserver") as client:
            first = await client.post("/v1/operations/claim", json=claim_payload)
        assert first.status_code == 200
        claim = first.json()
        assert claim["decision"] == "EXECUTE"

        await reset_engine()
        main_module = importlib.reload(main_module)
        second_transport = ASGITransport(app=main_module.app, raise_app_exceptions=False)
        async with AsyncClient(transport=second_transport, base_url="http://testserver") as client:
            active_retry = await client.post("/v1/operations/claim", json=claim_payload)
            resolved = await client.post(
                f"/v1/operations/{claim['operation_id']}/resolve",
                headers={"X-Execution-Token": claim["execution_token"]},
                json={
                    "outcome": "SUCCEEDED",
                    "result": {"provider_reference": "persisted"},
                },
            )
        assert active_retry.status_code == 200
        assert active_retry.json()["decision"] == "IN_PROGRESS"
        assert active_retry.json()["operation_id"] == claim["operation_id"]
        assert resolved.status_code == 200

        await reset_engine()
        main_module = importlib.reload(main_module)
        third_transport = ASGITransport(app=main_module.app, raise_app_exceptions=False)
        async with AsyncClient(transport=third_transport, base_url="http://testserver") as client:
            replay = await client.post("/v1/operations/claim", json=claim_payload)
        assert replay.status_code == 200
        assert replay.json()["decision"] == "REPLAY"
        assert replay.json()["operation_id"] == claim["operation_id"]
        assert replay.json()["result"] == {"provider_reference": "persisted"}
    finally:
        await reset_engine()
