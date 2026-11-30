"""scripts/prompt_change_triggers.py: a prompt change must trigger the LLM eval workflow."""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("triggers", REPO / "scripts" / "prompt_change_triggers.py")
triggers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(triggers)


def test_prompt_change_runs_the_llm_eval() -> None:
    assert triggers.triggered(["config/prompts/draft_reply.md"])["llm-eval.yml"] is True


def test_pipeline_code_runs_it_and_frontend_does_not() -> None:
    assert triggers.triggered(["services/pipeline-worker/riq_pipeline/draft.py"])["llm-eval.yml"] is True
    assert triggers.triggered(["frontend/src/App.tsx"])["llm-eval.yml"] is False


def test_glob_rules() -> None:
    assert triggers.glob_to_regex("config/prompts/**").match("config/prompts/a/b.md")
    assert not triggers.glob_to_regex("config/*.yaml").match("config/prompts/x.yaml")
