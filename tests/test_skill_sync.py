"""Static hosted skill safety checks."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import NamedTuple, cast

import pytest

from scripts.generate_skill import (
    GenerationFailure,
    render_template,
    validate_capture_consistency,
)
from src.oncegate.canonical import intent_fingerprint
from src.oncegate.schemas import ClaimRequest, ResolveRequest

BASE_URL = "https://oncegate.vercel.app"
GITHUB_RAW_URL = "https://raw.githubusercontent.com/rajpatilrobotics/oncegate/main/SKILL.md"
QUICK_PATH_HEADING = "## 90-second harmless evaluator path"
PROCEDURE_HEADING = "## Non-negotiable agent procedure"
HISTORICAL_HEADING = "## 1. Claim an operation"
TEMPLATE_SUFFIX_SHA256 = "e5395bffe1c251abb61dfd99ccf5ebf5d6b803a14f1e99fe01f3ad8a9a4f0eee"
RENDERED_SUFFIX_SHA256 = "c169b0d899de824107c7007041f892724aca0499f8c3055782210b55fb8a46e4"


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


def quick_path_section(document: str) -> str:
    """Return only the evaluator-first section."""
    start = document.index(QUICK_PATH_HEADING)
    end = document.index(PROCEDURE_HEADING, start)
    return document[start:end]


def first_shell_block(document: str) -> str:
    """Extract the first shell fence from the evaluator path."""
    section = quick_path_section(document)
    start = section.index("```sh\n") + len("```sh\n")
    end = section.index("\n```", start)
    return section[start:end]


def historical_section(document: str) -> str:
    """Scope captured evidence extraction away from the evaluator example."""
    return document[document.index(HISTORICAL_HEADING) :]


def published_capture_evidence(document: str) -> CaptureEvidence:
    """Parse the existing coherent historical evidence from one rendered skill."""
    historical = historical_section(document)
    return CaptureEvidence(
        claim_request=json_assignment(historical, "CLAIM_REQUEST"),
        resolve_request=json_assignment(historical, "RESOLVE_REQUEST"),
        execute=json_block_after(historical, "Captured historical `EXECUTE` response"),
        in_progress=json_block_after(historical, "permission was active returned"),
        resolved=json_block_after(historical, "Captured historical resolution response"),
        replay=json_block_after(historical, "historical matching claim after success"),
        inspection=json_block_after(historical, "Captured inspection response"),
    )


def render_with_published_evidence(template: str, document: str) -> str:
    """Render offline using only the already-published, verified transcript."""
    evidence = published_capture_evidence(document)
    return render_template(
        template,
        base_url=BASE_URL,
        github_raw_url=GITHUB_RAW_URL,
        claim_request=evidence.claim_request,
        resolve_request=evidence.resolve_request,
        health=json_block_after(document, "`/healthz` checks function liveness"),
        readiness=json_block_after(document, "`/readyz` checks database readiness"),
        execute=evidence.execute,
        in_progress=evidence.in_progress,
        resolved=evidence.resolved,
        replay=evidence.replay,
        inspection=evidence.inspection,
        raw_token="offline-render-sentinel-not-present",
    )


def test_root_and_public_skill_are_identical_and_contain_no_raw_token() -> None:
    root = Path("SKILL.md").read_bytes()
    public = Path("public/skill.md").read_bytes()
    assert root == public
    text = root.decode("utf-8")
    assert "# OnceGate" in text
    assert "EXECUTE" in text
    assert "AMBIGUOUS" in text
    assert not re.search(r"ogt_[A-Za-z0-9_-]{20,}", text)


def test_evaluator_path_is_first_compact_workflow_and_matches_all_copies() -> None:
    template = Path("SKILL.template.md").read_text(encoding="utf-8")
    root = Path("SKILL.md").read_text(encoding="utf-8")
    public = Path("public/skill.md").read_text(encoding="utf-8")

    for document in (template, root, public):
        assert document.count(QUICK_PATH_HEADING) == 1
        assert document.index("Never send passwords") < document.index(QUICK_PATH_HEADING)
        assert document.index(QUICK_PATH_HEADING) < document.index(PROCEDURE_HEADING)
        assert document.index(PROCEDURE_HEADING) < document.index(HISTORICAL_HEADING)
        section = quick_path_section(document)
        assert document.index("```") == document.index("```", document.index(QUICK_PATH_HEADING))
        assert len(section.split()) <= 750

    normalized_template = quick_path_section(template).replace("{{BASE_URL}}", BASE_URL)
    assert normalized_template == quick_path_section(root)
    assert quick_path_section(root) == quick_path_section(public)


def test_evaluator_path_executes_actual_offline_body_construction() -> None:
    document = Path("SKILL.md").read_text(encoding="utf-8")
    section = quick_path_section(document)
    snippet = first_shell_block(document)

    assert snippet.count('RUN_ID="$(') == 1
    assert snippet.count("od -An -N16 -tx1 /dev/urandom") == 1
    assert snippet.count("EVAL_CLAIM_BODY=") == 1
    forbidden_schemes = tuple(f"{scheme}://" for scheme in ("http", "https"))
    for forbidden in ("curl", *forbidden_schemes, "wget", "/dev/tcp", " nc "):
        assert forbidden not in snippet

    probe = (
        f'{snippet}\nprintf \'%s\\n%s\\n%s\\n\' "$RUN_ID" "$EVAL_CLAIM_BODY" "$EVAL_RESOLVE_BODY"\n'
    )
    completed = subprocess.run(
        ["/bin/sh", "-eu"],
        input=probe,
        text=True,
        capture_output=True,
        check=True,
        timeout=3,
    )
    run_id, claim_text, resolve_text = completed.stdout.splitlines()
    assert re.fullmatch(r"[0-9a-f]{32}", run_id)
    assert "$RUN_ID" not in claim_text
    assert "$RUN_ID" not in resolve_text

    claim_body = json.loads(claim_text)
    resolve_body = json.loads(resolve_text)
    claim = ClaimRequest.model_validate(claim_body)
    resolution = ResolveRequest.model_validate(resolve_body)
    assert claim.scope == f"nanda-eval:{run_id}"
    assert claim.idempotency_key == f"simulate-message:{run_id}"
    assert claim.intent == {
        "channel": "simulation",
        "message_id": f"MESSAGE-{run_id}",
        "simulation": True,
    }
    assert claim.lease_seconds == 120
    assert resolution.result == {"provider_reference": f"simulated-{run_id}"}
    assert section.count('-d "$EVAL_CLAIM_BODY"') == 3


def test_evaluator_path_contract_sequence_and_safety_are_explicit() -> None:
    section = quick_path_section(Path("SKILL.md").read_text(encoding="utf-8"))
    markers = (
        "1. **READY.**",
        "2. **EXECUTE.**",
        "3. **IN_PROGRESS.**",
        "4. **Local no-op.**",
        "5. **SUCCEEDED.**",
        "6. **REPLAY.**",
        "7. **USE_STORED_RESULT.**",
        "**Pass oracle:**",
    )
    positions = [section.index(marker) for marker in markers]
    assert positions == sorted(positions)

    for required in (
        "/readyz",
        "/v1/operations/claim",
        "/v1/operations/$OPERATION_ID/resolve",
        "/v1/operations/$OPERATION_ID",
        "X-Execution-Token",
        "simulate_message",
        '"simulation":true',
        "native HTTP and JSON parsing as the primary path",
        "not a dependency-free shell JSON parser",
        "Never generate a new idempotency key",
        "set +x",
        "unset EXECUTION_TOKEN EXECUTE_RESPONSE",
        "Contact no payment",
        "fails closed when the downstream outcome is uncertain",
    ):
        assert required in section


def test_evaluator_path_preserves_existing_skill_suffix_bytes() -> None:
    template = Path("SKILL.template.md").read_text(encoding="utf-8")
    root = Path("SKILL.md").read_text(encoding="utf-8")
    public = Path("public/skill.md").read_text(encoding="utf-8")
    template_suffix = template[template.index(PROCEDURE_HEADING) :].encode()
    root_suffix = root[root.index(PROCEDURE_HEADING) :].encode()
    public_suffix = public[public.index(PROCEDURE_HEADING) :].encode()
    assert hashlib.sha256(template_suffix).hexdigest() == TEMPLATE_SUFFIX_SHA256
    assert hashlib.sha256(root_suffix).hexdigest() == RENDERED_SUFFIX_SHA256
    assert root_suffix == public_suffix


def test_template_offline_render_reproduces_published_skill() -> None:
    template = Path("SKILL.template.md").read_text(encoding="utf-8")
    document = Path("SKILL.md").read_text(encoding="utf-8")
    assert render_with_published_evidence(template, document) == document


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
    historical = historical_section(document)
    claim_request = json_assignment(historical, "CLAIM_REQUEST")
    resolve_request = json_assignment(historical, "RESOLVE_REQUEST")
    execute = json_block_after(historical, "Captured historical `EXECUTE` response")
    in_progress = json_block_after(historical, "permission was active returned")
    resolved = json_block_after(historical, "Captured historical resolution response")
    replay = json_block_after(historical, "historical matching claim after success")
    inspection = json_block_after(historical, "Captured inspection response")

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
    assert not re.search(r"\{\{[A-Z0-9_]+\}\}", document)
    assert "BEGIN PRIVATE KEY" not in document
    assert not re.search(r"https://[^\s/:@]+:[^\s/@]+@", document)
