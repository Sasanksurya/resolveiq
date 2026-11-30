"""JSON logs with a correlation id (the case id) on every line.

    from riq_pipeline.logjson import setup_logging, correlation
    setup_logging("pipeline-worker")
    with correlation("RIQ-10002"):
        log.info(json.dumps({"event": "job_done"}))
    # {"ts": "...", "level": "INFO", "service": "pipeline-worker", "logger": "riq.worker",
    #  "correlation_id": "RIQ-10002", "event": "job_done"}

Most ResolveIQ log calls already pass `json.dumps({...})` as the message; the formatter merges
those fields into the line instead of double-encoding them. A plain-text message lands in "msg".
The correlation id lives in a context variable, so it follows the work through function calls
(and FastAPI's threadpool) without being passed around. If a message already names a case_id,
that is used when no correlation is set.

LOG_FORMAT=text switches back to the old human-readable lines (handy in a terminal).
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

_correlation: contextvars.ContextVar[str | None] = contextvars.ContextVar("riq_correlation_id", default=None)
RESERVED = {"ts", "level", "service", "logger"}


def current_correlation_id() -> str | None:
    return _correlation.get()


def set_correlation_id(value: str | None) -> contextvars.Token:
    return _correlation.set(value)


def reset_correlation_id(token: contextvars.Token) -> None:
    _correlation.reset(token)


@contextmanager
def correlation(value: str | None) -> Iterator[None]:
    token = _correlation.set(value)
    try:
        yield
    finally:
        _correlation.reset(token)


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str) -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        line: dict = {"ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
                      "level": record.levelname, "service": self.service, "logger": record.name}
        message = record.getMessage()
        fields = _as_dict(message)
        cid = _correlation.get() or (fields or {}).get("case_id")
        if cid:
            line["correlation_id"] = cid
        if fields is not None:
            line.update({k: v for k, v in fields.items() if k not in RESERVED})
        else:
            line["msg"] = message
        if record.exc_info:
            line["exc"] = self.formatException(record.exc_info)
        return json.dumps(line, default=str, ensure_ascii=False)


def _as_dict(message: str) -> dict | None:
    if not message.startswith("{"):
        return None
    try:
        parsed = json.loads(message)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def setup_logging(service: str, level: int = logging.INFO) -> None:
    """Replace the root handlers with one JSON line per record on stdout (idempotent)."""
    handler = logging.StreamHandler(sys.stdout)
    if (os.environ.get("LOG_FORMAT") or "json").strip().lower() == "text":
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    else:
        handler.setFormatter(JsonFormatter(service))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for noisy in ("httpx", "httpcore"):  # one INFO line per HTTP call drowns the useful ones
        logging.getLogger(noisy).setLevel(logging.WARNING)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):  # uvicorn's own lines go JSON too
        logging.getLogger(name).handlers[:] = []
        logging.getLogger(name).propagate = True
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _DropProbes) for f in access.filters):
        access.addFilter(_DropProbes())


class _DropProbes(logging.Filter):
    """Prometheus scrapes and health probes every few seconds would bury the real requests."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        return not any(f" {p} " in message or f'"{p}' in message for p in ("/metrics", "/health"))
