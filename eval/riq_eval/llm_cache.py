"""A cache of LLM answers for evaluation runs, keyed by (model, prompt, input).

The key is a SHA-256 over:
  * the model (chain) name that was asked,
  * the prompt: the system prompt plus the output JSON schema, and
  * the input: the redacted complaint plus any context.
Change the prompt or the schema and every key changes, so the next run calls
the LLM for real and the new prompt is scored honestly. Leave them alone and a
rerun costs 0 tokens.

The file (eval/cache/llm_answers.jsonl) is committed so CI can replay it. It
holds hashes and the validated answers only, never complaint text.

Modes:
  replay  cache only; a miss raises LLMFailed (the pipeline then routes the
          case to a human) and is counted, so the run can be marked invalid
  fill    a miss calls the live model and stores the answer. Only the main
          model is used (no fallback), so every cached answer comes from the
          production model; a daily-limit error stops the whole run (DailyLimit)
          so it can resume tomorrow
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from riq_pipeline.llm import LLMFailed, StructuredLLM
from riq_pipeline.redact import RedactedText

CACHE_PATH = Path(__file__).resolve().parents[1] / "cache" / "llm_answers.jsonl"
Mode = Literal["replay", "fill"]


class DailyLimit(Exception):
    """The provider's daily quota ran out: stop the run, resume tomorrow."""


class SchemaNotAllowed(LLMFailed):
    """This run does not score answers of this kind (e.g. drafts before Session 5)."""


def prompt_hash(system: str, schema: type[BaseModel]) -> str:
    payload = json.dumps({"system": system, "schema": schema.model_json_schema()}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def cache_key(model: str, system: str, schema: type[BaseModel], complaint: str, context: str) -> str:
    payload = json.dumps({"model": model, "prompt": prompt_hash(system, schema),
                          "input": hashlib.sha256(f"{context}\x00{complaint}".encode()).hexdigest()})
    return hashlib.sha256(payload.encode()).hexdigest()


def is_daily_limit(error: Exception) -> bool:
    text = str(error).lower()
    return "per day" in text or "(tpd)" in text or "(rpd)" in text


@dataclass
class CacheStats:
    hits: int = 0
    misses: int = 0
    live_calls: int = 0
    refused: dict[str, int] = field(default_factory=dict)  # schema name -> calls refused


class CachedLLM:
    """A StructuredLLM that answers from the cache first."""

    def __init__(self, model_name: str, live: StructuredLLM | None = None, mode: Mode = "replay",
                 allowed_schemas: set[str] | None = None, path: Path = CACHE_PATH,
                 max_live_calls: int | None = None) -> None:
        if mode == "fill" and live is None:
            raise ValueError("fill mode needs a live model")
        self.name = model_name
        self.live, self.mode, self.path = live, mode, path
        self.allowed = allowed_schemas
        self.max_live_calls = max_live_calls
        self.stats = CacheStats()
        self.answers: dict[str, dict] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    self.answers[row["key"]] = row

    def ask[M: BaseModel](self, system: str, complaint: RedactedText, schema: type[M],
                          context: str = "") -> M:
        kind = schema.__name__
        if self.allowed is not None and kind not in self.allowed:
            self.stats.refused[kind] = self.stats.refused.get(kind, 0) + 1
            raise SchemaNotAllowed(f"{kind} answers are not scored in this run")
        key = cache_key(self.name, system, schema, complaint, context)
        if key in self.answers:
            self.stats.hits += 1
            return schema.model_validate(self.answers[key]["answer"])
        self.stats.misses += 1
        if self.mode == "replay":
            raise LLMFailed(f"cache miss for {kind} (replay mode makes no live calls)")
        if self.max_live_calls is not None and self.stats.live_calls >= self.max_live_calls:
            raise DailyLimit(f"stopped after {self.stats.live_calls} live calls (--max-live-calls)")
        assert self.live is not None
        self.stats.live_calls += 1
        try:
            answer = self.live.ask(system, complaint, schema, context)
        except LLMFailed as exc:
            if is_daily_limit(exc):
                raise DailyLimit(str(exc)) from exc
            raise
        self._store(key, kind, prompt_hash(system, schema), answer)
        return answer

    def _store(self, key: str, kind: str, phash: str, answer: BaseModel) -> None:
        row = {"key": key, "model": self.name, "schema": kind, "prompt_hash": phash,
               "answer": answer.model_dump(mode="json"),
               "cached_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        self.answers[key] = row
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
