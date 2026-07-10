"""Prove one winner from concurrent OnceGate claims, then prove durable replay."""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from collections import Counter
from typing import cast

import httpx


class DemoFailure(RuntimeError):
    """Raised when the concurrency evidence violates the contract."""


def response_json(
    response: httpx.Response,
    label: str,
    *,
    require_no_store: bool = True,
) -> dict[str, object]:
    """Validate a response without including its body in diagnostics."""
    if response.status_code != 200:
        raise DemoFailure(f"{label} returned HTTP {response.status_code}")
    if require_no_store:
        cache_control = response.headers.get("cache-control", "").lower()
        if "no-store" not in cache_control:
            raise DemoFailure(f"{label} is missing Cache-Control: no-store")
    try:
        body: object = response.json()
    except ValueError as exc:
        raise DemoFailure(f"{label} did not return JSON") from exc
    if not isinstance(body, dict):
        raise DemoFailure(f"{label} did not return a JSON object")
    return cast(dict[str, object], body)


def require_string(body: dict[str, object], field: str, label: str) -> str:
    """Read a required string without exposing its value in diagnostics."""
    value = body.get(field)
    if not isinstance(value, str) or not value:
        raise DemoFailure(f"{label} is missing string field {field!r}")
    return value


def decision(body: dict[str, object], label: str) -> str:
    """Read one decision."""
    value = body.get("decision")
    if not isinstance(value, str):
        raise DemoFailure(f"{label} is missing a decision")
    return value


async def synchronized_claim(
    client: httpx.AsyncClient,
    barrier: asyncio.Barrier,
    payload: dict[str, object],
    index: int,
) -> dict[str, object]:
    """Wait at a local barrier before submitting one claim."""
    await barrier.wait()
    response = await client.post("/v1/operations/claim", json=payload)
    return response_json(response, f"claim {index}")


async def claim_batch(
    client: httpx.AsyncClient,
    payload: dict[str, object],
    count: int,
) -> list[dict[str, object]]:
    """Launch a barrier-synchronized claim batch."""
    barrier = asyncio.Barrier(count + 1)
    tasks = [
        asyncio.create_task(synchronized_claim(client, barrier, payload, index))
        for index in range(count)
    ]
    await barrier.wait()
    return list(await asyncio.gather(*tasks))


async def run_demo(base_url: str, *, claims: int, timeout_seconds: float) -> None:
    """Run the one-winner and all-replay proof."""
    suffix = uuid.uuid4().hex[:16]
    scope = f"concurrency-{suffix}"
    key = f"refund:{suffix}"
    payload: dict[str, object] = {
        "scope": scope,
        "idempotency_key": key,
        "action": "simulate_refund",
        "intent": {
            "order_id": f"ORDER-{suffix}",
            "amount_cents": 4200,
            "currency": "USD",
            "simulation": True,
        },
        "owner_id": "oncegate-concurrency-demo",
        "lease_seconds": 60,
    }
    limits = httpx.Limits(max_connections=claims + 2, max_keepalive_connections=0)
    timeout = httpx.Timeout(timeout_seconds)

    async with httpx.AsyncClient(
        base_url=base_url,
        timeout=timeout,
        limits=limits,
        # Never forward an execution capability through a redirect.
        follow_redirects=False,
    ) as client:
        first_batch = await claim_batch(client, payload, claims)
        first_counts = Counter(
            decision(body, f"first batch response {index}")
            for index, body in enumerate(first_batch)
        )
        expected_first = Counter({"EXECUTE": 1, "IN_PROGRESS": claims - 1})
        if first_counts != expected_first:
            raise DemoFailure("one-winner proof returned unexpected decision counts")

        winner = next(body for body in first_batch if body.get("decision") == "EXECUTE")
        operation_id = require_string(winner, "operation_id", "winning claim")
        execution_token = require_string(winner, "execution_token", "winning claim")
        attempt = winner.get("attempt")
        if attempt != 1:
            raise DemoFailure("winning claim did not create attempt 1")

        for index, body in enumerate(first_batch):
            if body.get("operation_id") != operation_id:
                raise DemoFailure(f"first batch response {index} used another operation")
            if body.get("decision") != "EXECUTE" and body.get("execution_token") is not None:
                raise DemoFailure(f"first batch response {index} exposed an extra token")

        result = {"provider_reference": f"simulated-{suffix}"}
        resolved = response_json(
            await client.post(
                f"/v1/operations/{operation_id}/resolve",
                headers={"X-Execution-Token": execution_token},
                json={"outcome": "SUCCEEDED", "result": result},
            ),
            "winner resolution",
        )
        if resolved.get("state") != "SUCCEEDED":
            raise DemoFailure("winner resolution did not produce SUCCEEDED")
        del execution_token

        replay_batch = await claim_batch(client, payload, claims)
        replay_counts = Counter(
            decision(body, f"replay response {index}") for index, body in enumerate(replay_batch)
        )
        if replay_counts != Counter({"REPLAY": claims}):
            raise DemoFailure("replay proof returned unexpected decision counts")
        for index, body in enumerate(replay_batch):
            if body.get("operation_id") != operation_id:
                raise DemoFailure(f"replay response {index} used another operation")
            if body.get("result") != result:
                raise DemoFailure(f"replay response {index} changed the stored result")
            if body.get("execution_token") is not None:
                raise DemoFailure(f"replay response {index} exposed a token")

    print("OnceGate concurrency demo passed")
    print(f"scope: {scope}")
    print(f"operation: {operation_id}")
    print(f"first batch: {claims} claims -> 1 EXECUTE, {claims - 1} IN_PROGRESS")
    print(f"after resolution: {claims} claims -> {claims} REPLAY")
    print("external side effects performed: 0 (simulation only)")


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="OnceGate API origin")
    parser.add_argument(
        "--claims",
        type=int,
        default=20,
        help="Concurrent claims per batch, from 20 through 100 (default: 20)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="Per-request timeout in seconds (default: 30)",
    )
    return parser.parse_args()


def main() -> int:
    """CLI entrypoint."""
    args = parse_args()
    claims = int(args.claims)
    if not 20 <= claims <= 100:
        print("FAILED: --claims must be from 20 through 100", file=sys.stderr)
        return 2
    try:
        asyncio.run(
            run_demo(
                str(args.base_url).rstrip("/"),
                claims=claims,
                timeout_seconds=float(args.timeout),
            )
        )
    except DemoFailure as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    except httpx.HTTPError:
        print("FAILED: an HTTP transport error occurred", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
