"""Real PostgreSQL concurrency proof."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import cast

from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.oncegate.models import Attempt, Operation


async def _simultaneous_claims(
    client: AsyncClient, payload: dict[str, object], count: int = 20
) -> list[dict[str, object]]:
    barrier = asyncio.Barrier(count + 1)

    async def one_claim() -> dict[str, object]:
        await barrier.wait()
        response = await client.post("/v1/operations/claim", json=payload)
        assert response.status_code == 200, response.text
        return cast(dict[str, object], response.json())

    tasks = [asyncio.create_task(one_claim()) for _ in range(count)]
    await barrier.wait()
    return await asyncio.gather(*tasks)


async def test_twenty_matching_claims_then_twenty_replays(
    client: AsyncClient,
    claim_payload: dict[str, object],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    responses = await _simultaneous_claims(client, claim_payload)
    decisions = [response["decision"] for response in responses]
    assert decisions.count("EXECUTE") == 1
    assert decisions.count("IN_PROGRESS") == 19
    assert len({response["operation_id"] for response in responses}) == 1
    assert len({response["fingerprint"] for response in responses}) == 1
    assert {response["attempt"] for response in responses} == {1}

    winner = next(response for response in responses if response["decision"] == "EXECUTE")
    assert sum(response["execution_token"] is not None for response in responses) == 1

    async with session_factory() as session:
        operations = await session.scalar(select(func.count()).select_from(Operation))
        attempts = await session.scalar(select(func.count()).select_from(Attempt))
    assert operations == 1
    assert attempts == 1

    result = {"provider_reference": "concurrency_proof"}
    resolved = await client.post(
        f"/v1/operations/{winner['operation_id']}/resolve",
        headers={"X-Execution-Token": cast(str, winner["execution_token"])},
        json={"outcome": "SUCCEEDED", "result": result},
    )
    assert resolved.status_code == 200

    replays = await _simultaneous_claims(client, claim_payload)
    assert [response["decision"] for response in replays] == ["REPLAY"] * 20
    assert all(response["result"] == result for response in replays)
    assert all(response["execution_token"] is None for response in replays)


async def test_twenty_claims_after_release_create_one_second_attempt(
    client: AsyncClient, claim_payload: dict[str, object]
) -> None:
    first = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    released = await client.post(
        f"/v1/operations/{first['operation_id']}/resolve",
        headers={"X-Execution-Token": first["execution_token"]},
        json={"outcome": "NOT_EXECUTED", "result": {"reason": "not accepted"}},
    )
    assert released.status_code == 200

    responses = await _simultaneous_claims(client, claim_payload)
    decisions = [response["decision"] for response in responses]
    assert decisions.count("EXECUTE") == 1
    assert decisions.count("IN_PROGRESS") == 19
    assert {response["attempt"] for response in responses} == {2}


async def test_racing_identical_resolutions_are_both_idempotent(
    client: AsyncClient, claim_payload: dict[str, object]
) -> None:
    claim = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    barrier = asyncio.Barrier(3)

    async def resolve_once() -> tuple[int, dict[str, object]]:
        await barrier.wait()
        response = await client.post(
            f"/v1/operations/{claim['operation_id']}/resolve",
            headers={"X-Execution-Token": cast(str, claim["execution_token"])},
            json={
                "outcome": "SUCCEEDED",
                "result": {"provider_reference": "same-result"},
            },
        )
        return response.status_code, cast(dict[str, object], response.json())

    tasks = [asyncio.create_task(resolve_once()) for _ in range(2)]
    await barrier.wait()
    responses = await asyncio.gather(*tasks)

    assert [status for status, _body in responses] == [200, 200]
    assert responses[0][1] == responses[1][1]


async def test_racing_contradictory_resolutions_serialize_to_200_and_409(
    client: AsyncClient, claim_payload: dict[str, object]
) -> None:
    claim = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    barrier = asyncio.Barrier(3)
    resolutions: list[dict[str, object]] = [
        {"outcome": "SUCCEEDED", "result": {"provider_reference": "won"}},
        {"outcome": "UNKNOWN", "result": {"reason": "uncertain"}},
    ]

    async def resolve_once(payload: dict[str, object]) -> tuple[int, dict[str, object]]:
        await barrier.wait()
        response = await client.post(
            f"/v1/operations/{claim['operation_id']}/resolve",
            headers={"X-Execution-Token": cast(str, claim["execution_token"])},
            json=payload,
        )
        return response.status_code, cast(dict[str, object], response.json())

    tasks = [asyncio.create_task(resolve_once(payload)) for payload in resolutions]
    await barrier.wait()
    responses = await asyncio.gather(*tasks)

    assert sorted(status for status, _body in responses) == [200, 409]
    rejected = next(body for status, body in responses if status == 409)
    assert cast(dict[str, object], rejected["error"])["code"] == "CONTRADICTORY_RESOLUTION"

    inspection = (await client.get(f"/v1/operations/{claim['operation_id']}")).json()
    accepted_index = next(index for index, response in enumerate(responses) if response[0] == 200)
    expected_state = (
        "SUCCEEDED" if resolutions[accepted_index]["outcome"] == "SUCCEEDED" else "AMBIGUOUS"
    )
    assert inspection["state"] == expected_state


async def test_racing_claim_and_successful_resolution_never_grants_twice(
    client: AsyncClient, claim_payload: dict[str, object]
) -> None:
    claim = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    barrier = asyncio.Barrier(3)

    async def matching_claim() -> dict[str, object]:
        await barrier.wait()
        response = await client.post("/v1/operations/claim", json=claim_payload)
        assert response.status_code == 200
        return cast(dict[str, object], response.json())

    async def resolve() -> int:
        await barrier.wait()
        response = await client.post(
            f"/v1/operations/{claim['operation_id']}/resolve",
            headers={"X-Execution-Token": cast(str, claim["execution_token"])},
            json={"outcome": "SUCCEEDED", "result": {"provider_reference": "race"}},
        )
        return response.status_code

    claim_task = asyncio.create_task(matching_claim())
    resolution_task = asyncio.create_task(resolve())
    await barrier.wait()
    raced_claim, resolution_status = await asyncio.gather(claim_task, resolution_task)

    assert resolution_status == 200
    assert raced_claim["decision"] in {"IN_PROGRESS", "REPLAY"}
    assert raced_claim["decision"] != "EXECUTE"
    final = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    assert final["decision"] == "REPLAY"


async def test_racing_expiry_and_late_resolution_has_only_legal_outcomes(
    client: AsyncClient,
    claim_payload: dict[str, object],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    claim = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    async with session_factory.begin() as session:
        await session.execute(
            update(Attempt)
            .where(Attempt.operation_id == claim["operation_id"])
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )

    barrier = asyncio.Barrier(3)

    async def observe_expiry() -> dict[str, object]:
        await barrier.wait()
        response = await client.post("/v1/operations/claim", json=claim_payload)
        assert response.status_code == 200
        return cast(dict[str, object], response.json())

    async def late_success() -> int:
        await barrier.wait()
        response = await client.post(
            f"/v1/operations/{claim['operation_id']}/resolve",
            headers={"X-Execution-Token": cast(str, claim["execution_token"])},
            json={"outcome": "SUCCEEDED", "result": {"provider_reference": "late-race"}},
        )
        return response.status_code

    expiry_task = asyncio.create_task(observe_expiry())
    resolution_task = asyncio.create_task(late_success())
    await barrier.wait()
    expiry_response, resolution_status = await asyncio.gather(expiry_task, resolution_task)

    assert resolution_status == 200
    assert expiry_response["decision"] in {"AMBIGUOUS", "REPLAY"}
    assert expiry_response["decision"] != "EXECUTE"
    final = (await client.post("/v1/operations/claim", json=claim_payload)).json()
    assert final["decision"] == "REPLAY"
    assert final["result"] == {"provider_reference": "late-race"}
