"""Run the mock bank inside the gateway's process, on a localhost-only port.

A second Python process would cost about 70 MB of the 512 MB, so it runs in a thread.
The mock bank's package is called `app`, like the gateway's, so it is imported with the
gateway's modules briefly set aside; afterwards each side keeps its own.
"""

from __future__ import annotations

import importlib
import sys
import threading
import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[2] / "mock-bank"


def _is_app(name: str) -> bool:
    return name == "app" or name.startswith("app.")


def load(root: Path = ROOT) -> FastAPI:
    ours = {name: sys.modules.pop(name) for name in [n for n in sys.modules if _is_app(n)]}
    sys.path.insert(0, str(root))
    try:
        return importlib.import_module("app.main").create_app()
    finally:
        sys.path.remove(str(root))
        for name in [n for n in sys.modules if _is_app(n)]:
            del sys.modules[name]
        sys.modules.update(ours)


def start(port: int, timeout_s: float = 120, app: FastAPI | None = None) -> uvicorn.Server:
    """Serve on 127.0.0.1:port in a daemon thread; returns once it accepts requests.

    Pass `app` (from load()) to serve from a background thread: load() swaps modules in
    sys.modules, so call it before any other thread is importing."""
    server = uvicorn.Server(uvicorn.Config(app or load(), host="127.0.0.1", port=port, log_config=None,
                                           access_log=False))
    threading.Thread(target=server.run, name="mock-bank", daemon=True).start()
    deadline = time.monotonic() + timeout_s
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError(f"mock bank did not start on port {port}")
        time.sleep(0.05)
    return server
