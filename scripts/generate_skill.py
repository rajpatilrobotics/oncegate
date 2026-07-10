"""Generate both skill copies from approved live HTTPS responses without leaking tokens."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import uuid
from pathlib import Path
from typing import cast
from urllib.parse import urlparse

import httpx

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    # Direct script execution adds scripts/, not the repository root, to sys.path.
    sys.path.insert(0, str(REPOSITORY_ROOT))

from src.oncegate.canonical import canonical_bytes, intent_fingerprint  # noqa: E402

TEMPLATE_PATH = REPOSITORY_ROOT / "SKILL.template.md"
ROOT_OUTPUT_PATH = REPOSITORY_ROOT / "SKILL.md"
PUBLIC_OUTPUT_PATH = REPOSITORY_ROOT / "public" / "skill.md"
DEFAULT_GITHUB_RAW_URL = "https://raw.githubusercontent.com/rajpatilrobotics/oncegate/main/SKILL.md"
REDACTED_TOKEN = "[redacted after capture]"
PLACEHOLDER_PATTERN = re.compile(r"\{\{[A-Z0-9_]+\}\}")
TOKEN_PATTERN = re.compile(r"\bogt_[A-Za-z0-9_-]{8,}\b")


class GenerationFailure(RuntimeError):
    """Raised when live evidence is unsafe or does not match the contract."""


def validate_https_origin(value: str, label: str) -> str:
    """Require one clean public HTTPS origin with no path, query, or credentials."""
    normalized = value.rstrip("/")
    parsed = urlparse(normalized)
    if parsed.scheme != "https" or not parsed.hostname:
        raise GenerationFailure(f"{label} must be a public HTTPS URL")
    if parsed.username or parsed.password:
        raise GenerationFailure(f"{label} must not contain credentials")
    if parsed.path or parsed.params or parsed.query or parsed.fragment:
        raise GenerationFailure(f"{label} must be an origin without a path or query")
    if parsed.hostname in {"localhost", "127.0.0.1", "::1"}:
        raise GenerationFailure(f"{label} must not point to localhost")
    return normalized


def validate_https_url(value: str, label: str) -> str:
    """Require a credential-free public HTTPS URL."""
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.hostname:
        raise GenerationFailure(f"{label} must be a public HTTPS URL")
    if parsed.username or parsed.password:
        raise GenerationFailure(f"{label} must not contain credentials")
    if parsed.hostname in {"localhost", "127.0.0.1", "::1"}:
        raise GenerationFailure(f"{label} must not point to localhost")
    return value


def response_json(
    response: httpx.Response,
    label: str,
    *,
    require_no_store: bool = False,
) -> dict[str, object]:
    """Validate a response while keeping its untrusted body out of diagnostics."""
    if response.status_code != 200:
        raise GenerationFailure(f"{label} returned HTTP {response.status_code}")
    if require_no_store:
        cache_control = response.headers.get("cache-control", "").lower()
        if "no-store" not in cache_control:
            raise GenerationFailure(f"{label} is missing Cache-Control: no-store")
    try:
        body: object = response.json()
    except ValueError as exc:
        raise GenerationFailure(f"{label} did not return JSON") from exc
    if not isinstance(body, dict):
        raise GenerationFailure(f"{label} did not return a JSON object")
    return cast(dict[str, object], body)


def require_string(body: dict[str, object], field: str, label: str) -> str:
    """Read a string field without copying its value into an error."""
    value = body.get(field)
    if not isinstance(value, str) or not value:
        raise GenerationFailure(f"{label} is missing string field {field!r}")
    return value


def require_decision(body: dict[str, object], expected: str, label: str) -> None:
    """Require one domain decision."""
    if body.get("decision") != expected:
        raise GenerationFailure(f"{label} did not return {expected}")


def pretty_json(body: dict[str, object]) -> str:
    """Render a captured JSON object deterministically for Markdown."""
    return json.dumps(body, ensure_ascii=False, indent=2, sort_keys=True)


def validate_capture_consistency(
    *,
    claim_request: dict[str, object],
    resolve_request: dict[str, object],
    execute: dict[str, object],
    in_progress: dict[str, object],
    resolved: dict[str, object],
    replay: dict[str, object],
    inspection: dict[str, object],
) -> None:
    """Prove that every publishable request and response is one coherent transcript."""
    action = require_string(claim_request, "action", "captured claim request")
    scope = require_string(claim_request, "scope", "captured claim request")
    idempotency_key = require_string(
        claim_request,
        "idempotency_key",
        "captured claim request",
    )
    intent = claim_request.get("intent")
    if not isinstance(intent, dict):
        raise GenerationFailure("captured claim request is missing an object intent")

    expected_fingerprint = intent_fingerprint(action, intent)
    for label, response in (
        ("EXECUTE", execute),
        ("IN_PROGRESS", in_progress),
        ("REPLAY", replay),
        ("inspection", inspection),
    ):
        if response.get("fingerprint") != expected_fingerprint:
            raise GenerationFailure(f"{label} fingerprint does not match the captured request")

    operation_id = require_string(execute, "operation_id", "EXECUTE response")
    for label, response in (
        ("IN_PROGRESS", in_progress),
        ("resolution", resolved),
        ("REPLAY", replay),
        ("inspection", inspection),
    ):
        if response.get("operation_id") != operation_id:
            raise GenerationFailure(f"{label} operation ID does not match EXECUTE")

    for field, expected_value in (
        ("scope", scope),
        ("idempotency_key", idempotency_key),
        ("action", action),
    ):
        if inspection.get(field) != expected_value:
            raise GenerationFailure(f"inspection {field} does not match the captured request")

    if resolve_request.get("outcome") != "SUCCEEDED":
        raise GenerationFailure("captured resolution request must report SUCCEEDED")
    expected_result = resolve_request.get("result")
    if not isinstance(expected_result, dict):
        raise GenerationFailure("captured resolution request is missing an object result")
    expected_result_bytes = canonical_bytes(expected_result, max_bytes=None)
    for label, response in (
        ("resolution", resolved),
        ("REPLAY", replay),
        ("inspection", inspection),
    ):
        response_result = response.get("result")
        if not isinstance(response_result, dict) or (
            canonical_bytes(response_result, max_bytes=None) != expected_result_bytes
        ):
            raise GenerationFailure(
                f"{label} result does not match the captured resolution request"
            )


def render_template(
    template: str,
    *,
    base_url: str,
    github_raw_url: str,
    claim_request: dict[str, object],
    resolve_request: dict[str, object],
    health: dict[str, object],
    readiness: dict[str, object],
    execute: dict[str, object],
    in_progress: dict[str, object],
    resolved: dict[str, object],
    replay: dict[str, object],
    inspection: dict[str, object],
    raw_token: str,
) -> str:
    """Render one publishable skill and prove that the raw token is absent."""
    validate_capture_consistency(
        claim_request=claim_request,
        resolve_request=resolve_request,
        execute=execute,
        in_progress=in_progress,
        resolved=resolved,
        replay=replay,
        inspection=inspection,
    )
    redacted_execute = dict(execute)
    redacted_execute["execution_token"] = REDACTED_TOKEN
    replacements = {
        "{{BASE_URL}}": base_url,
        "{{GITHUB_RAW_SKILL_URL}}": github_raw_url,
        "{{CLAIM_REQUEST}}": pretty_json(claim_request),
        "{{RESOLVE_REQUEST}}": pretty_json(resolve_request),
        "{{EXECUTE_RESPONSE}}": pretty_json(redacted_execute),
        "{{IN_PROGRESS_RESPONSE}}": pretty_json(in_progress),
        "{{RESOLVE_RESPONSE}}": pretty_json(resolved),
        "{{REPLAY_RESPONSE}}": pretty_json(replay),
        "{{INSPECTION_RESPONSE}}": pretty_json(inspection),
        "{{HEALTH_RESPONSE}}": pretty_json(health),
        "{{READINESS_RESPONSE}}": pretty_json(readiness),
    }
    rendered = template
    for placeholder, replacement in replacements.items():
        if placeholder not in rendered:
            raise GenerationFailure(f"template is missing {placeholder}")
        rendered = rendered.replace(placeholder, replacement)

    unresolved = sorted(set(PLACEHOLDER_PATTERN.findall(rendered)))
    if unresolved:
        raise GenerationFailure(f"unresolved template markers remain: {unresolved}")
    if raw_token in rendered:
        raise GenerationFailure("the raw execution token reached rendered output")
    if TOKEN_PATTERN.search(rendered):
        raise GenerationFailure("a token-shaped string reached rendered output")
    lowered = rendered.lower()
    if "localhost" in lowered or "127.0.0.1" in lowered:
        raise GenerationFailure("localhost text reached production skill output")
    if "replace_" in lowered or "replace-with" in lowered:
        raise GenerationFailure("placeholder text reached production skill output")
    return rendered


def write_identical_outputs(rendered: str) -> None:
    """Write the already-safe bytes to both fixed repository locations."""
    encoded = rendered.encode("utf-8")
    if not encoded.endswith(b"\n"):
        encoded += b"\n"
    if not PUBLIC_OUTPUT_PATH.parent.is_dir():
        raise GenerationFailure("public output directory does not exist")

    root_temporary = ROOT_OUTPUT_PATH.with_suffix(".md.tmp")
    public_temporary = PUBLIC_OUTPUT_PATH.with_suffix(".md.tmp")
    try:
        root_temporary.write_bytes(encoded)
        public_temporary.write_bytes(encoded)
        if root_temporary.read_bytes() != public_temporary.read_bytes():
            raise GenerationFailure("temporary skill outputs differ")
        root_temporary.replace(ROOT_OUTPUT_PATH)
        public_temporary.replace(PUBLIC_OUTPUT_PATH)
    finally:
        root_temporary.unlink(missing_ok=True)
        public_temporary.unlink(missing_ok=True)

    if ROOT_OUTPUT_PATH.read_bytes() != PUBLIC_OUTPUT_PATH.read_bytes():
        raise GenerationFailure("final skill outputs differ")


async def capture_and_generate(
    base_url: str,
    github_raw_url: str,
    *,
    timeout_seconds: float,
) -> str:
    """Capture a harmless successful operation and render both skill copies."""
    suffix = uuid.uuid4().hex[:16]
    claim_request: dict[str, object] = {
        "scope": f"skill-generation-{suffix}",
        "idempotency_key": f"demo-message:{suffix}",
        "action": "simulate_message",
        "intent": {
            "message_id": f"MESSAGE-{suffix}",
            "channel": "simulation",
            "simulation": True,
        },
        "owner_id": "oncegate-skill-generator",
        "lease_seconds": 60,
    }
    result = {"provider_reference": f"simulated-{suffix}"}
    resolve_request: dict[str, object] = {
        "outcome": "SUCCEEDED",
        "result": result,
    }
    timeout = httpx.Timeout(timeout_seconds)

    async with httpx.AsyncClient(
        base_url=base_url,
        timeout=timeout,
        # The capture URL must be canonical; redirects must never receive the
        # execution-token header used by the resolution request.
        follow_redirects=False,
    ) as client:
        health = response_json(await client.get("/healthz"), "health")
        if health.get("status") != "ok":
            raise GenerationFailure("health did not report status ok")

        readiness = response_json(await client.get("/readyz"), "readiness")
        if readiness.get("database") != "reachable":
            raise GenerationFailure("readiness did not report a reachable database")

        execute = response_json(
            await client.post("/v1/operations/claim", json=claim_request),
            "first claim",
            require_no_store=True,
        )
        require_decision(execute, "EXECUTE", "first claim")
        operation_id = require_string(execute, "operation_id", "first claim")
        execution_token = require_string(execute, "execution_token", "first claim")

        in_progress = response_json(
            await client.post("/v1/operations/claim", json=claim_request),
            "matching active claim",
            require_no_store=True,
        )
        require_decision(in_progress, "IN_PROGRESS", "matching active claim")
        if in_progress.get("execution_token") is not None:
            raise GenerationFailure("IN_PROGRESS unexpectedly returned a token")

        resolved = response_json(
            await client.post(
                f"/v1/operations/{operation_id}/resolve",
                headers={"X-Execution-Token": execution_token},
                json=resolve_request,
            ),
            "successful resolution",
            require_no_store=True,
        )
        if resolved.get("state") != "SUCCEEDED":
            raise GenerationFailure("resolution did not produce SUCCEEDED")

        replay = response_json(
            await client.post("/v1/operations/claim", json=claim_request),
            "completed retry",
            require_no_store=True,
        )
        require_decision(replay, "REPLAY", "completed retry")
        if replay.get("result") != result:
            raise GenerationFailure("REPLAY changed the stored result")

        inspection = response_json(
            await client.get(f"/v1/operations/{operation_id}"),
            "inspection",
            require_no_store=True,
        )
        if "execution_token" in inspection:
            raise GenerationFailure("inspection exposed an execution token field")

    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    rendered = render_template(
        template,
        base_url=base_url,
        github_raw_url=github_raw_url,
        claim_request=claim_request,
        resolve_request=resolve_request,
        health=health,
        readiness=readiness,
        execute=execute,
        in_progress=in_progress,
        resolved=resolved,
        replay=replay,
        inspection=inspection,
        raw_token=execution_token,
    )
    del execution_token
    write_identical_outputs(rendered)
    return operation_id


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url",
        required=True,
        help="Approved anonymous Vercel production origin",
    )
    parser.add_argument(
        "--github-raw-url",
        default=DEFAULT_GITHUB_RAW_URL,
        help="Public raw GitHub fallback URL",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=20.0,
        help="Per-request timeout in seconds (default: 20)",
    )
    return parser.parse_args()


def main() -> int:
    """CLI entrypoint."""
    args = parse_args()
    try:
        base_url = validate_https_origin(str(args.base_url), "--base-url")
        github_raw_url = validate_https_url(str(args.github_raw_url), "--github-raw-url")
        operation_id = asyncio.run(
            capture_and_generate(
                base_url,
                github_raw_url,
                timeout_seconds=float(args.timeout),
            )
        )
    except GenerationFailure as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1
    except httpx.HTTPError:
        print("FAILED: an HTTP transport error occurred", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"FAILED: local file error ({exc.__class__.__name__})", file=sys.stderr)
        return 1

    print("Generated byte-identical production skill files")
    print(f"source operation: {operation_id}")
    print(f"root output: {ROOT_OUTPUT_PATH}")
    print(f"static output: {PUBLIC_OUTPUT_PATH}")
    print("execution token: retained only in memory, resolved, and redacted")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
