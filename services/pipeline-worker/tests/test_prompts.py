"""Prompt versioning: files, lock, and the version travelling with every call and draft."""

from __future__ import annotations

import json
import logging
import shutil

import pytest
from riq_pipeline import prompts
from riq_pipeline.classify import system_prompt
from riq_pipeline.draft import SYSTEM, draft_reply
from riq_pipeline.mock_llm import MockLLM

from tests.test_draft import RETRIEVAL, TEXT, VERIFIED


def test_every_prompt_is_locked_at_its_version() -> None:
    assert prompts.lock_problems() == []          # CI: fails when a prompt changed without a version bump


def test_prompts_carry_their_version() -> None:
    assert (SYSTEM.prompt_id, SYSTEM.prompt_version) == ("draft_reply", 1)
    p = system_prompt()
    assert p.prompt_id == "classify_second_opinion" and "DIGITAL_BANKING" in p and "{categories}" not in p


def _copy(tmp_path):
    for f in prompts.PROMPTS_DIR.iterdir():
        shutil.copy(f, tmp_path / f.name)
    return tmp_path


def test_changing_text_without_a_version_bump_is_caught(tmp_path) -> None:
    d = _copy(tmp_path)
    f = d / "draft_reply.md"
    f.write_text(f.read_text().replace("Plain, polite English.", "Plain, friendly English."))
    [problem] = prompts.lock_problems(d)
    assert "draft_reply@v1" in problem and "bump" in problem


def test_a_bumped_version_must_be_locked_then_passes(tmp_path) -> None:
    d = _copy(tmp_path)
    f = d / "draft_reply.md"
    f.write_text(f.read_text().replace("version: 1", "version: 2").replace("Plain, polite", "Plain, friendly"))
    assert any("not in prompts.lock.json" in p for p in prompts.lock_problems(d))
    lock = prompts.write_lock(d)
    assert set(lock["draft_reply"]) == {"1", "2"}  # history kept
    assert prompts.lock_problems(d) == []


def test_render_needs_every_variable() -> None:
    with pytest.raises(KeyError):
        prompts.load("classify_second_opinion").render(categories="x")


def test_draft_records_prompt_version_model_and_tokens(caplog) -> None:
    caplog.set_level(logging.INFO, logger="riq_pipeline.llm")
    r = draft_reply(VERIFIED, RETRIEVAL, TEXT, MockLLM())
    assert r.status == "drafted" and r.prompt == "draft_reply@v1" and r.model == "mock-llm"
    assert r.usage["in"] > 100 and r.usage["estimated"] is True
    [line] = [json.loads(rec.getMessage()) for rec in caplog.records if '"llm_call"' in rec.getMessage()]
    assert line["prompt_id"] == "draft_reply" and line["prompt_version"] == 1 and line["model"] == "mock-llm"
    assert line["tokens_in"] == r.usage["in"] and line["outcome"] == "ok"
