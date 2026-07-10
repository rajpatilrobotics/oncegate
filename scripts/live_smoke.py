"""Run a harmless end-to-end OnceGate smoke test without printing execution tokens."""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
import time
import uuid
from typing import cast

import httpx

TOKEN_PATTERN = re.compile(r"\bogt_[A-Za-z0-9_-]{8,}\b")


class SmokeFailure(RuntimeError):
    """Raised when a live response violates the public contract."""


def response_json(
    response: httpx.Response,
    label: str,
    *,
    status_code: int = 200,
    require_no_store: bool = False,
) -> dict[str, object]:
    """Return a JSON object while keeping response bodies out of diagnostics."""
    if response.status_code != status_code:
        raise SmokeFailure(f"{label} returned HTTP {response.status_code}")
    if require_no_store:
        cache_control = response.headers.get("cache-control", "").lower()
        if "no-store" not in cache_control:
            raise SmokeFailure(f"{label} is missing Cache-Control: no-store")
    try:
        body: object = response.json()
    except ValueError as exc:
        raise SmokeFailure(f"{label} did not return JSON") from exc
    if not isinstance(body, dict):
        raise SmokeFailure(f"{label} did not return a JSON object")
    return cast(dict[str, object], body)


def require_string(body: dict[str, object], field: str, label: str) -> str:
    """Read one required string without ever including its value in an error."""
    value = body.get(field)
    if not isinstance(value, str) or not value:
        raise SmokeFailure(f"{label} is missing string field {field!r}")
    return value


def require_decision(body: dict[str, object], expected: str, label: str) -> None:
    """Require one stable domain decision."""
    actual = body.get("decision")
    if actual != expected:
        raise SmokeFailure(f"{label} did not return the expected {expected} decision")


def claim_payload(
    *,
    scope: str,
    key: str,
    amount_cents: int,
    lease_seconds: int,
) -> dict[str, object]:
    """Create harmless deterministic intent for one randomized demo key."""
    return {
        "scope": scope,
        "idempotency_key": key,
        "action": "simulate_refund",
        "intent": {
            "order_id": f"ORDER-{key.rsplit(':', maxsplit=1)[-1]}",
            "amount_cents": amount_cents,
            "currency": "USD",
            "simulation": True,
        },
        "owner_id": "oncegate-live-smoke",
        "lease_seconds": lease_seconds,
    }


async def run_smoke(
    base_url: str,
    *,
    timeout_seconds: float,
    check_skill: bool,
) -> None:
    """Exercise all five decisions plus successful resolution."""
    suffix = uuid.uuid4().hex[:16]
    scope = f"smoke-{suffix}"
    main_payload = claim_payload(
        scope=scope,
        key=f"refund:{suffix}",
        amount_cents=2500,
        lease_seconds=60,
    )
    ambiguous_payload = claim_payload(
        scope=scope,
        key=f"expiry:{suffix}",
        amount_cents=3100,
        lease_seconds=5,
    )
    timeout = httpx.Timeout(timeout_seconds)
    limits = httpx.Limits(max_connections=10, max_keepalive_connections=5)

    async with httpx.AsyncClient(
        base_url=base_url,
        timeout=timeout,
        limits=limits,
        # A redirect on an authenticated resolution could forward the bearer
        # token to another origin. The production URL must be canonical.
        follow_redirects=False,
    ) as client:
        cold_started_at = time.perf_counter()
        manifest = response_json(await client.get("/"), "service manifest")
        cold_latency = time.perf_counter() - cold_started_at
        if manifest.get("service") != "OnceGate":
            raise SmokeFailure("service manifest did not identify OnceGate")

        warm_started_at = time.perf_counter()
        warm_manifest = response_json(await client.get("/"), "warm service manifest")
        warm_latency = time.perf_counter() - warm_started_at
        if warm_manifest != manifest:
            raise SmokeFailure("warm service manifest changed")
        if cold_latency >= 30 or warm_latency >= 30:
            raise SmokeFailure("cold or warm request exceeded the 30-second function limit")

        health = response_json(await client.get("/healthz"), "health")
        if health.get("status") != "ok":
            raise SmokeFailure("health did not report status ok")

        readiness = response_json(await client.get("/readyz"), "readiness")
        if readiness.get("database") != "reachable":
            raise SmokeFailure("readiness did not report a reachable database")

        docs = await client.get("/docs")
        if docs.status_code != 200 or "text/html" not in docs.headers.get("content-type", ""):
            raise SmokeFailure("FastAPI docs were not anonymously reachable")

        openapi = response_json(await client.get("/openapi.json"), "OpenAPI document")
        paths = openapi.get("paths")
        if not isinstance(paths, dict) or "/v1/operations/claim" not in paths:
            raise SmokeFailure("OpenAPI is missing the claim endpoint")

        if check_skill:
            skill_response = await client.get("/skill.md")
            if skill_response.status_code != 200:
                raise SmokeFailure(f"static skill returned HTTP {skill_response.status_code}")
            content_type = skill_response.headers.get("content-type", "").lower()
            if "text/markdown" not in content_type and "text/plain" not in content_type:
                raise SmokeFailure("static skill has an unexpected Content-Type")
            if "Only `decision: EXECUTE`" not in skill_response.text:
                raise SmokeFailure("static skill is missing the execution safety rule")
            cache_control = skill_response.headers.get("cache-control", "").lower()
            if "must-revalidate" not in cache_control or "max-age=0" not in cache_control:
                raise SmokeFailure("static skill has unsafe cache headers")
            skill_lower = skill_response.text.lower()
            if "localhost" in skill_lower or "127.0.0.1" in skill_lower:
                raise SmokeFailure("static skill still contains a localhost URL")
            if "{{" in skill_response.text or "oncegate.example" in skill_lower:
                raise SmokeFailure("static skill still contains a placeholder")
            if TOKEN_PATTERN.search(skill_response.text):
                raise SmokeFailure("static skill contains a token-shaped value")

        execute = response_json(
            await client.post("/v1/operations/claim", json=main_payload),
            "first claim",
            require_no_store=True,
        )
        require_decision(execute, "EXECUTE", "first claim")
        operation_id = require_string(execute, "operation_id", "first claim")
        execution_token = require_string(execute, "execution_token", "first claim")

        in_progress = response_json(
            await client.post("/v1/operations/claim", json=main_payload),
            "matching active claim",
            require_no_store=True,
        )
        require_decision(in_progress, "IN_PROGRESS", "matching active claim")
        if in_progress.get("execution_token") is not None:
            raise SmokeFailure("IN_PROGRESS unexpectedly returned an execution token")

        conflict_payload = claim_payload(
            scope=scope,
            key=f"refund:{suffix}",
            amount_cents=2501,
            lease_seconds=60,
        )
        conflict = response_json(
            await client.post("/v1/operations/claim", json=conflict_payload),
            "conflicting claim",
            require_no_store=True,
        )
        require_decision(conflict, "CONFLICT", "conflicting claim")

        result = {"provider_reference": f"simulated-{suffix}"}
        resolved = response_json(
            await client.post(
                f"/v1/operations/{operation_id}/resolve",
                headers={"X-Execution-Token": execution_token},
                json={"outcome": "SUCCEEDED", "result": result},
            ),
            "successful resolution",
            require_no_store=True,
        )
        if resolved.get("state") != "SUCCEEDED":
            raise SmokeFailure("successful resolution did not produce SUCCEEDED")
        if resolved.get("safe_next_action") != "USE_STORED_RESULT":
            raise SmokeFailure("successful resolution returned an unsafe next action")

        replay = response_json(
            await client.post("/v1/operations/claim", json=main_payload),
            "completed retry",
            require_no_store=True,
        )
        require_decision(replay, "REPLAY", "completed retry")
        if replay.get("result") != result:
            raise SmokeFailure("REPLAY did not return the immutable result")

        inspection = response_json(
            await client.get(f"/v1/operations/{operation_id}"),
            "inspection",
            require_no_store=True,
        )
        if inspection.get("safe_next_action") != "USE_STORED_RESULT":
            raise SmokeFailure("inspection returned an unsafe next action")
        if "execution_token" in inspection:
            raise SmokeFailure("inspection exposed an execution token field")

        expiring = response_json(
            await client.post("/v1/operations/claim", json=ambiguous_payload),
            "expiring claim",
            require_no_store=True,
        )
        require_decision(expiring, "EXECUTE", "expiring claim")
        expiring_operation_id = require_string(expiring, "operation_id", "expiring claim")
        expiring_token = require_string(expiring, "execution_token", "expiring claim")

        # This is a simulation only: no downstream side effect is invoked.
        await asyncio.sleep(6.0)
        ambiguous = response_json(
            await client.post("/v1/operations/claim", json=ambiguous_payload),
            "expired retry",
            require_no_store=True,
        )
        require_decision(ambiguous, "AMBIGUOUS", "expired retry")
        if ambiguous.get("execution_token") is not None:
            raise SmokeFailure("AMBIGUOUS unexpectedly returned an execution token")

        # Remove the only raw token references before reporting safe summaries.
        del execution_token
        del expiring_token

    print("OnceGate live smoke passed")
    print(f"first request latency: {cold_latency:.3f}s")
    print(f"warm request latency: {warm_latency:.3f}s")
    print(f"scope: {scope}")
    print(f"completed operation: {operation_id}")
    print(f"expired operation: {expiring_operation_id}")
    print("decisions: EXECUTE, IN_PROGRESS, CONFLICT, REPLAY, AMBIGUOUS")
    print("resolution: SUCCEEDED -> USE_STORED_RESULT")


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url",
        required=True,
        help="OnceGate origin, for example http://127.0.0.1:8000",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=20.0,
        help="Per-request timeout in seconds (default: 20)",
    )
    parser.add_argument(
        "--check-skill",
        action="store_true",
        help="Also require the Vercel-hosted static /skill.md asset",
    )
    return parser.parse_args()


def main() -> int:
    """CLI entrypoint."""
    args = parse_args()
    base_url = str(args.base_url).rstrip("/")
    try:
        asyncio.run(
            run_smoke(
                base_url,
                timeout_seconds=float(args.timeout),
                check_skill=bool(args.check_skill),
            )
        )
    except SmokeFailure as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    except httpx.HTTPError:
        print("FAILED: an HTTP transport error occurred", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
