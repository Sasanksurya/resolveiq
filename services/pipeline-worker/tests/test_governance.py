"""docs/governance must match the code (scripts/check_governance.py); runs in CI with these tests."""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("check_governance", REPO / "scripts" / "check_governance.py")
gov = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gov)


def test_governance_docs_match_the_code() -> None:
    failed = [(name, detail) for name, ok, detail in gov.checks() if not ok]
    assert failed == []


def test_the_check_catches_drift(tmp_path, monkeypatch) -> None:
    copy = tmp_path / "governance"
    shutil.copytree(gov.GOV, copy)
    pii = copy / "data-and-pii.md"
    pii.write_text(pii.read_text().replace("`IN_AADHAAR`, ", ""))
    llm = copy / "model-card-llm.md"
    llm.write_text(llm.read_text().replace("| `draft_reply` | **v1**", "| `draft_reply` | **v0**"))
    monkeypatch.setattr(gov, "GOV", copy)
    failed = {name for name, ok, _ in gov.checks() if not ok}
    assert failed == {"PII doc lists every redacted entity", "prompt card lists every prompt at its current version"}
