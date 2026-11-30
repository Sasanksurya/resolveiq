"""Optional export of LLM calls to Langfuse. Off unless LANGFUSE_ENABLED=1.

Every call is already one structured log line (llm.py: event "llm_call" with prompt id/version,
model, tokens, latency). This module only forwards that event to Langfuse when you opt in:

    LANGFUSE_ENABLED=1  LANGFUSE_PUBLIC_KEY=pk-...  LANGFUSE_SECRET_KEY=sk-...  [LANGFUSE_HOST=...]
    uv add langfuse     # not a default dependency

Sign up for the free Langfuse Hobby plan (cloud.langfuse.com) to get the keys. Any error here
is logged once and ignored: tracing must never break a case.
"""

from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)
_state: dict = {"client": None, "disabled": False}


def enabled() -> bool:
    return os.environ.get("LANGFUSE_ENABLED", "0") == "1" and not _state["disabled"]


def _client():
    if _state["client"] is None:
        try:
            from langfuse import Langfuse  # type: ignore[import-not-found]

            _state["client"] = Langfuse()
        except Exception as exc:  # noqa: BLE001 - package missing or keys wrong: turn off, say so once
            _state["disabled"] = True
            log.warning("Langfuse export disabled: %s: %s", type(exc).__name__, exc)
            return None
    return _state["client"]


def record_llm_call(event: dict) -> None:
    if not enabled():
        return
    client = _client()
    if client is None:
        return
    try:
        client.create_event(name="llm_call", metadata=event)  # Langfuse SDK v3
    except Exception as exc:  # noqa: BLE001
        _state["disabled"] = True
        log.warning("Langfuse export failed, disabled: %s", type(exc).__name__)
