"""Static hosted skill safety checks."""

from __future__ import annotations

import json
import re
from pathlib import Path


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
