"""HTTP contract tests for OnceGate."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from copy import deepcopy
from typing import cast

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.oncegate.canonical import MAX_CANONICAL_BYTES, canonical_bytes
from src.oncegate.db import get_session


async def test_manifest_health_readiness_and_openapi(client: AsyncClient) -> None:
    manifest = await client.get("/")
    assert manifest.status_code == 200
    assert manifest.json()["service"] == "OnceGate"
    assert "literally exactly-once" in manifest.json()["guarantee"]

    health = await client.get("/healthz")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "version": "1.0.0"}

    readiness = await client.get("/readyz")
    assert readiness.status_code == 200
    assert readiness.json() == {
        "status": "ok",
        "database": "reachable",
        "version": "1.0.0",
    }

    openapi = await client.get("/openapi.json")
    assert openapi.status_code == 200
    document = openapi.json()
    assert "/v1/operations/claim" in document["paths"]
    assert "ErrorResponse" in document["components"]["schemas"]
    claim_responses = document["paths"]["/v1/operations/claim"]["post"]["responses"]
    assert claim_responses["422"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/ErrorResponse"
    )
    resolve_responses = document["paths"]["/v1/operations/{operation_id}/resolve"]["post"][
        "responses"
    ]
    assert {"403", "404", "409", "413", "422", "500", "503"}.issubset(resolve_responses)


async def test_claim_resolve_replay_and_inspect(
    client: AsyncClient, claim_payload: dict[str, object]
) -> None:
    first = await client.post("/v1/operations/claim", json=claim_payload)
    assert first.status_code == 200
    assert first.headers["cache-control"] == "no-store"
    first_body = first.json()
    assert first_body["decision"] == "EXECUTE"
    assert first_body["state"] == "CLAIMED"
    assert first_body["attempt"] == 1
    assert first_body["execution_token"].startswith("ogt_")
    assert first_body["result"] is None

    retry = await client.post("/v1/operations/claim", json=claim_payload)
    assert retry.status_code == 200
    assert retry.headers["cache-control"] == "no-store"
    assert retry.json()["decision"] == "IN_PROGRESS"
    assert retry.json()["operation_id"] == first_body["operation_id"]
    assert retry.json()["execution_token"] is None

    conflict_payload = deepcopy(claim_payload)
    assert isinstance(conflict_payload["intent"], dict)
    conflict_payload["intent"]["amount_cents"] = 12501
    conflict = await client.post("/v1/operations/claim", json=conflict_payload)
    assert conflict.status_code == 200
    assert conflict.headers["cache-control"] == "no-store"
    assert conflict.json()["decision"] == "CONFLICT"
    assert conflict.json()["execution_token"] is None
    assert conflict.json()["result"] is None

    result = {"provider_reference": "msg_8472"}
    resolved = await client.post(
        f"/v1/operations/{first_body['operation_id']}/resolve",
        headers={"X-Execution-Token": first_body["execution_token"]},
        json={"outcome": "SUCCEEDED", "result": result},
    )
    assert resolved.status_code == 200
    assert resolved.headers["cache-control"] == "no-store"
    assert resolved.json()["safe_next_action"] == "USE_STORED_RESULT"

    inspection = await client.get(f"/v1/operations/{first_body['operation_id']}")
    assert inspection.status_code == 200
    assert inspection.headers["cache-control"] == "no-store"
    inspected = inspection.json()
    assert inspected["state"] == "SUCCEEDED"
    assert inspected["result"] == result
    assert "execution_token" not in inspected
    assert "intent" not in inspected

    replay = await client.post("/v1/operations/claim", json=claim_payload)
    assert replay.status_code == 200
    assert replay.headers["cache-control"] == "no-store"
    assert replay.json()["decision"] == "REPLAY"
    assert replay.json()["result"] == result
    assert replay.json()["execution_token"] is None


async def test_identical_resolution_is_idempotent_and_contradiction_is_rejected(
    client: AsyncClient, claim_payload: dict[str, object]
) -> None:
    claim = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    url = f"/v1/operations/{claim['operation_id']}/resolve"
    headers = {"X-Execution-Token": claim["execution_token"]}

    first = await client.post(
        url,
        headers=headers,
        json={"outcome": "SUCCEEDED", "result": {"b": 2, "a": 1}},
    )
    repeated = await client.post(
        url,
        headers=headers,
        json={"result": {"a": 1, "b": 2}, "outcome": "SUCCEEDED"},
    )
    assert first.status_code == repeated.status_code == 200
    assert first.json() == repeated.json()

    contradiction = await client.post(
        url,
        headers=headers,
        json={"outcome": "UNKNOWN", "result": {"reason": "changed"}},
    )
    assert contradiction.status_code == 409
    assert contradiction.json() == {
        "error": {
            "code": "CONTRADICTORY_RESOLUTION",
            "message": (
                "This attempt has already been resolved with a different outcome or result."
            ),
            "retryable": False,
        }
    }


async def test_stable_validation_and_token_errors(
    client: AsyncClient, claim_payload: dict[str, object]
) -> None:
    invalid = deepcopy(claim_payload)
    invalid["lease_seconds"] = "60"
    response = await client.post("/v1/operations/claim", json=invalid)
    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "error": {
            "code": "VALIDATION_ERROR",
            "message": "The request is invalid.",
            "retryable": False,
        }
    }

    claim = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    missing = await client.post(
        f"/v1/operations/{claim['operation_id']}/resolve",
        json={"outcome": "UNKNOWN", "result": {"reason": "timeout"}},
    )
    assert missing.status_code == 403
    assert missing.json()["error"]["code"] == "INVALID_EXECUTION_TOKEN"

    not_found = await client.get("/v1/operations/op_not-found")
    assert not_found.status_code == 404
    assert not_found.json()["error"]["code"] == "OPERATION_NOT_FOUND"


async def test_raw_body_limit_returns_stable_413(client: AsyncClient) -> None:
    response = await client.post(
        "/v1/operations/claim",
        content=b"{" + (b" " * (32 * 1024)) + b"}",
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


async def test_raw_body_limit_accepts_below_and_exact_boundary(
    client: AsyncClient, claim_payload: dict[str, object]
) -> None:
    encoded = json.dumps(claim_payload, separators=(",", ":")).encode("utf-8")
    below = encoded + (b" " * ((32 * 1024) - len(encoded) - 1))
    exact = encoded + (b" " * ((32 * 1024) - len(encoded)))
    assert len(below) == (32 * 1024) - 1
    assert len(exact) == 32 * 1024

    below_response = await client.post(
        "/v1/operations/claim",
        content=below,
        headers={"Content-Type": "application/json"},
    )
    exact_response = await client.post(
        "/v1/operations/claim",
        content=exact,
        headers={"Content-Type": "application/json"},
    )
    assert below_response.status_code == 200
    assert exact_response.status_code == 200


async def test_intent_and_resolution_result_canonical_size_boundaries(
    client: AsyncClient, claim_payload: dict[str, object]
) -> None:
    empty_size = len(canonical_bytes({"v": ""}, max_bytes=None))
    at_limit = {"v": "x" * (MAX_CANONICAL_BYTES - empty_size)}
    over_limit = {"v": "x" * (MAX_CANONICAL_BYTES - empty_size + 1)}

    exact_claim = deepcopy(claim_payload)
    exact_claim["intent"] = at_limit
    exact = await client.post("/v1/operations/claim", json=exact_claim)
    assert exact.status_code == 200

    oversized_claim = deepcopy(claim_payload)
    oversized_claim["idempotency_key"] = "oversized-intent"
    oversized_claim["intent"] = over_limit
    oversized = await client.post("/v1/operations/claim", json=oversized_claim)
    assert oversized.status_code == 413
    assert oversized.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"

    result_claim = deepcopy(claim_payload)
    result_claim["idempotency_key"] = "result-at-limit"
    result_permission = (await client.post("/v1/operations/claim", json=result_claim)).json()
    exact_result = await client.post(
        f"/v1/operations/{result_permission['operation_id']}/resolve",
        headers={"X-Execution-Token": result_permission["execution_token"]},
        json={"outcome": "SUCCEEDED", "result": at_limit},
    )
    assert exact_result.status_code == 200

    oversized_result_claim = deepcopy(claim_payload)
    oversized_result_claim["idempotency_key"] = "result-over-limit"
    oversized_permission = (
        await client.post("/v1/operations/claim", json=oversized_result_claim)
    ).json()
    oversized_result = await client.post(
        f"/v1/operations/{oversized_permission['operation_id']}/resolve",
        headers={"X-Execution-Token": oversized_permission["execution_token"]},
        json={"outcome": "SUCCEEDED", "result": over_limit},
    )
    assert oversized_result.status_code == 413


@pytest.mark.parametrize(
    ("field", "value", "expected_status"),
    [
        ("scope", "ab", 422),
        ("scope", "a" * 3, 200),
        ("scope", "a" * 100, 200),
        ("scope", "a" * 101, 422),
        ("idempotency_key", "ab", 422),
        ("idempotency_key", "k" * 3, 200),
        ("idempotency_key", "k" * 200, 200),
        ("idempotency_key", "k" * 201, 422),
        ("action", "", 422),
        ("action", "a", 200),
        ("action", "a" * 100, 200),
        ("action", "a" * 101, 422),
        ("owner_id", "", 422),
        ("owner_id", "a", 200),
        ("owner_id", "a" * 100, 200),
        ("owner_id", "a" * 101, 422),
        ("lease_seconds", 4, 422),
        ("lease_seconds", 5, 200),
        ("lease_seconds", 300, 200),
        ("lease_seconds", 301, 422),
        ("lease_seconds", True, 422),
    ],
)
async def test_request_field_boundaries_are_strict(
    client: AsyncClient,
    claim_payload: dict[str, object],
    field: str,
    value: object,
    expected_status: int,
) -> None:
    payload = deepcopy(claim_payload)
    payload[field] = value
    response = await client.post("/v1/operations/claim", json=payload)
    assert response.status_code == expected_status


@pytest.mark.parametrize(
    "payload_update",
    [
        {"intent": []},
        {"intent": None},
        {"intent": "not-an-object"},
        {"scope": 123},
        {"unexpected": "field"},
    ],
)
async def test_invalid_json_shapes_and_unknown_fields_are_rejected(
    client: AsyncClient,
    claim_payload: dict[str, object],
    payload_update: dict[str, object],
) -> None:
    payload = deepcopy(claim_payload)
    payload.update(payload_update)
    response = await client.post("/v1/operations/claim", json=payload)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize("body", [b"{", b'{"scope":"\xff"}'])
async def test_malformed_json_and_utf8_use_stable_validation_error(
    client: AsyncClient, body: bytes
) -> None:
    response = await client.post(
        "/v1/operations/claim",
        content=body,
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert response.json() == {
        "error": {
            "code": "VALIDATION_ERROR",
            "message": "The request is invalid.",
            "retryable": False,
        }
    }


async def test_non_finite_json_number_is_rejected(client: AsyncClient) -> None:
    response = await client.post(
        "/v1/operations/claim",
        content=(b'{"scope":"abc","idempotency_key":"key","action":"act","intent":{"value":NaN}}'),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_unknown_operation_precedes_malformed_token(client: AsyncClient) -> None:
    response = await client.post(
        "/v1/operations/op_does_not_exist/resolve",
        headers={"X-Execution-Token": "malformed"},
        json={"outcome": "UNKNOWN", "result": {"reason": "test"}},
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "OPERATION_NOT_FOUND"


async def test_unknown_routes_and_methods_use_stable_errors(client: AsyncClient) -> None:
    missing = await client.get("/not-a-route")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "ENDPOINT_NOT_FOUND"

    wrong_method = await client.put("/healthz")
    assert wrong_method.status_code == 405
    assert wrong_method.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


async def test_readiness_failure_is_sanitized(
    client: AsyncClient,
    app_instance: FastAPI,
) -> None:
    async def unavailable_session() -> AsyncIterator[AsyncSession]:
        raise SQLAlchemyError("secret database diagnostics")
        yield cast(AsyncSession, object())

    app_instance.dependency_overrides[get_session] = unavailable_session
    try:
        health = await client.get("/healthz")
        response = await client.get("/readyz")
    finally:
        app_instance.dependency_overrides.pop(get_session, None)

    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "DATABASE_UNAVAILABLE",
            "message": "The database is temporarily unavailable.",
            "retryable": True,
        }
    }
    assert "secret database diagnostics" not in response.text
