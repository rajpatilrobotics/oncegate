"""Static hosted skill safety checks."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import NamedTuple, cast

import pytest

from scripts.generate_skill import GenerationFailure, validate_capture_consistency
from src.oncegate.canonical import intent_fingerprint


class CaptureEvidence(NamedTuple):
    """One internally consistent historical transcript for generator tests."""

    claim_request: dict[str, object]
    resolve_request: dict[str, object]
    execute: dict[str, object]
    in_progress: dict[str, object]
    resolved: dict[str, object]
    replay: dict[str, object]
    inspection: dict[str, object]


def matching_capture_evidence() -> CaptureEvidence:
    """Build minimal evidence with the same invariants as a live capture."""
    operation_id = "op_consistent_example"
    claim_request: dict[str, object] = {
        "scope": "skill-generation-example",
        "idempotency_key": "demo-message:example",
        "action": "simulate_message",
        "intent": {
            "message_id": "MESSAGE-example",
            "channel": "simulation",
            "simulation": True,
        },
        "owner_id": "oncegate-skill-generator",
        "lease_seconds": 60,
    }
    action = cast(str, claim_request["action"])
    intent = cast(dict[str, object], claim_request["intent"])
    fingerprint = intent_fingerprint(action, intent)
    result = {"provider_reference": "simulated-example"}
    return CaptureEvidence(
        claim_request=claim_request,
        resolve_request={"outcome": "SUCCEEDED", "result": result},
        execute={
            "decision": "EXECUTE",
            "operation_id": operation_id,
            "fingerprint": fingerprint,
        },
        in_progress={
            "decision": "IN_PROGRESS",
            "operation_id": operation_id,
            "fingerprint": fingerprint,
        },
        resolved={
            "state": "SUCCEEDED",
            "operation_id": operation_id,
            "result": result,
        },
        replay={
            "decision": "REPLAY",
            "operation_id": operation_id,
            "fingerprint": fingerprint,
            "result": result,
        },
        inspection={
            "operation_id": operation_id,
            "scope": claim_request["scope"],
            "idempotency_key": claim_request["idempotency_key"],
            "action": claim_request["action"],
            "fingerprint": fingerprint,
            "result": result,
        },
    )


def validate_test_evidence(evidence: CaptureEvidence) -> None:
    """Call the production consistency guard with named test evidence."""
    validate_capture_consistency(
        claim_request=evidence.claim_request,
        resolve_request=evidence.resolve_request,
        execute=evidence.execute,
        in_progress=evidence.in_progress,
        resolved=evidence.resolved,
        replay=evidence.replay,
        inspection=evidence.inspection,
    )


def json_assignment(document: str, variable: str) -> dict[str, object]:
    """Extract one multiline shell JSON assignment from a rendered skill."""
    marker = f"{variable}='"
    start = document.index(marker) + len(marker)
    end = document.index("'\n\ncurl", start)
    parsed: object = json.loads(document[start:end])
    assert isinstance(parsed, dict)
    return cast(dict[str, object], parsed)


def json_block_after(document: str, marker: str) -> dict[str, object]:
    """Extract the first fenced JSON object following a stable label."""
    marker_start = document.index(marker)
    start = document.index("```json\n", marker_start) + len("```json\n")
    end = document.index("\n```", start)
    parsed: object = json.loads(document[start:end])
    assert isinstance(parsed, dict)
    return cast(dict[str, object], parsed)


def test_root_and_public_skill_are_identical_and_contain_no_raw_token() -> None:
    root = Path("SKILL.md").read_bytes()
    public = Path("public/skill.md").read_bytes()
    assert root == public
    text = root.decode("utf-8")
    assert "# OnceGate" in text
    assert "EXECUTE" in text
    assert "AMBIGUOUS" in text
    assert not re.search(r"ogt_[A-Za-z0-9_-]{20,}", text)


def test_token_bearing_scripts_never_follow_redirects() -> None:
    for script_name in ("live_smoke.py", "concurrency_demo.py", "generate_skill.py"):
        source = (Path("scripts") / script_name).read_text(encoding="utf-8")
        assert "follow_redirects=False" in source
        assert "follow_redirects=True" not in source


def test_generator_has_a_hard_production_skill_safety_gate() -> None:
    source = Path("scripts/generate_skill.py").read_text(encoding="utf-8")
    for required_guard in (
        "if raw_token in rendered:",
        "if TOKEN_PATTERN.search(rendered):",
        'if "localhost" in lowered or "127.0.0.1" in lowered:',
        "if unresolved:",
    ):
        assert required_guard in source

    capture_source = source[source.index("async def capture_and_generate") :]
    assert capture_source.index("rendered = render_template(") < capture_source.index(
        "write_identical_outputs(rendered)"
    )
    render_source = source[
        source.index("def render_template(") : source.index("def write_identical_outputs(")
    ]
    assert render_source.index("validate_capture_consistency(") < render_source.index(
        "redacted_execute = dict(execute)"
    )


def test_vercel_root_fastapi_configuration_is_deployable() -> None:
    config = json.loads(Path("vercel.json").read_text(encoding="utf-8"))
    assert config["framework"] == "fastapi"
    assert config["fluid"] is True
    assert config["regions"] == ["iad1"]
    assert "functions" not in config
    ignored = set(Path(".vercelignore").read_text(encoding="utf-8").splitlines())
    assert {".venv", "tests", "scripts", "migrations", "docs"}.issubset(ignored)
    assert {"/SKILL.md", "/SKILL.template.md"}.issubset(ignored)
    assert "SKILL.md" not in ignored


def test_skill_template_covers_every_public_endpoint() -> None:
    template = Path("SKILL.template.md").read_text(encoding="utf-8")
    endpoint_rows = {
        "/": "GET",
        "/v1/operations/claim": "POST",
        "/v1/operations/{operation_id}/resolve": "POST",
        "/v1/operations/{operation_id}": "GET",
        "/healthz": "GET",
        "/readyz": "GET",
        "/docs": "GET",
        "/openapi.json": "GET",
        "/skill.md": "GET",
    }
    lines = template.splitlines()
    for path, method in endpoint_rows.items():
        row = next(line for line in lines if f"| `{method}` | `{path}` |" in line)
        assert "curl" in row.lower()
        assert len(row.split("|")) == 6


def test_skill_template_renders_exact_historical_requests() -> None:
    template = Path("SKILL.template.md").read_text(encoding="utf-8")
    assert template.count("{{CLAIM_REQUEST}}") == 1
    assert template.count("{{RESOLVE_REQUEST}}") == 1
    assert '-d "$CLAIM_REQUEST"' in template
    assert '-d "$RESOLVE_REQUEST"' in template
    assert "Completed historical demonstration" in template
    assert "Do not reuse its `scope` or `idempotency_key`" in template
    assert '"action":"send_invoice"' not in template
    assert '"provider_reference":"msg_8472"' not in template


def test_capture_consistency_accepts_one_coherent_transcript() -> None:
    validate_test_evidence(matching_capture_evidence())


def test_capture_consistency_rejects_response_fingerprint_drift() -> None:
    for response_name in ("execute", "in_progress", "replay", "inspection"):
        evidence = matching_capture_evidence()
        responses: dict[str, dict[str, object]] = {
            "execute": evidence.execute,
            "in_progress": evidence.in_progress,
            "replay": evidence.replay,
            "inspection": evidence.inspection,
        }
        responses[response_name]["fingerprint"] = f"sha256:{'0' * 64}"
        with pytest.raises(GenerationFailure, match="fingerprint"):
            validate_test_evidence(evidence)


def test_capture_consistency_rejects_operation_id_drift() -> None:
    for response_name in ("in_progress", "resolved", "replay", "inspection"):
        evidence = matching_capture_evidence()
        responses: dict[str, dict[str, object]] = {
            "in_progress": evidence.in_progress,
            "resolved": evidence.resolved,
            "replay": evidence.replay,
            "inspection": evidence.inspection,
        }
        responses[response_name]["operation_id"] = "op_different"
        with pytest.raises(GenerationFailure, match="operation ID"):
            validate_test_evidence(evidence)


def test_capture_consistency_rejects_inspection_metadata_drift() -> None:
    for field in ("scope", "idempotency_key", "action"):
        evidence = matching_capture_evidence()
        evidence.inspection[field] = "different"
        with pytest.raises(GenerationFailure, match=field):
            validate_test_evidence(evidence)


def test_capture_consistency_rejects_resolution_result_drift() -> None:
    for response_name in ("resolved", "replay", "inspection"):
        evidence = matching_capture_evidence()
        responses: dict[str, dict[str, object]] = {
            "resolved": evidence.resolved,
            "replay": evidence.replay,
            "inspection": evidence.inspection,
        }
        responses[response_name]["result"] = {"provider_reference": "different"}
        with pytest.raises(GenerationFailure, match="result"):
            validate_test_evidence(evidence)

    evidence = matching_capture_evidence()
    evidence.resolve_request["result"] = {"provider_reference": 1}
    for response in (evidence.resolved, evidence.replay, evidence.inspection):
        response["result"] = {"provider_reference": True}
    with pytest.raises(GenerationFailure, match="result"):
        validate_test_evidence(evidence)


def test_published_skill_requests_and_responses_form_one_transcript() -> None:
    document = Path("SKILL.md").read_text(encoding="utf-8")
    claim_request = json_assignment(document, "CLAIM_REQUEST")
    resolve_request = json_assignment(document, "RESOLVE_REQUEST")
    execute = json_block_after(document, "Captured historical `EXECUTE` response")
    in_progress = json_block_after(document, "permission was active returned")
    resolved = json_block_after(document, "Captured historical resolution response")
    replay = json_block_after(document, "historical matching claim after success")
    inspection = json_block_after(document, "Captured inspection response")

    action = claim_request.get("action")
    intent = claim_request.get("intent")
    assert isinstance(action, str)
    assert isinstance(intent, dict)
    assert execute.get("fingerprint") == intent_fingerprint(action, intent)
    validate_capture_consistency(
        claim_request=claim_request,
        resolve_request=resolve_request,
        execute=execute,
        in_progress=in_progress,
        resolved=resolved,
        replay=replay,
        inspection=inspection,
    )
    assert "{{" not in document
    assert "localhost" not in document.lower()
    assert "127.0.0.1" not in document
