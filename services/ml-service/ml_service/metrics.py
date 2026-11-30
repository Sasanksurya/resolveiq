"""A small Prometheus exporter: counters, gauges, histograms and the text format.

    from riq_pipeline.metrics import counter, histogram, gauge, REGISTRY
    JOBS = counter("riq_jobs_total", "Pipeline jobs by outcome", ["outcome"])
    JOBS.inc(outcome="done")
    REGISTRY.render()          # what GET /metrics returns

Written by hand instead of adding prometheus-client: the exposition format is plain text and
this file is short enough to read in one go. ml-service has an identical copy
(ml_service/metrics.py); tests/test_metrics.py fails when the two drift apart.

* counter: only goes up (requests, errors, tokens). Prometheus' rate() turns it into "per second".
* gauge: a value right now (queue depth, breaker state). A gauge can read its value at scrape
  time from a callback (`gauge.set_callback(fn)`), so it is never stale.
* histogram: counts observations into buckets (latency). histogram_quantile() gives p95 from it.

`serve(port)` starts a tiny HTTP server for processes without an API (worker, notifier):
GET /metrics, GET /health, plus any extra POST routes you pass in.
"""

from __future__ import annotations

import json
import logging
import math
import threading
from collections.abc import Callable, Iterable, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger(__name__)

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
DEFAULT_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)

Labels = tuple[str, ...]


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _fmt_labels(names: Sequence[str], values: Sequence[str], extra: tuple[str, str] | None = None) -> str:
    pairs = [f'{n}="{_escape(str(v))}"' for n, v in zip(names, values, strict=True)]
    if extra:
        pairs.append(f'{extra[0]}="{extra[1]}"')
    return "{" + ",".join(pairs) + "}" if pairs else ""


def _fmt_value(v: float) -> str:
    if math.isinf(v):
        return "+Inf" if v > 0 else "-Inf"
    if math.isnan(v):
        return "NaN"
    return repr(float(v))


class _Metric:
    kind = "untyped"

    def __init__(self, name: str, help_text: str, labelnames: Sequence[str] = ()) -> None:
        self.name, self.help, self.labelnames = name, help_text, tuple(labelnames)
        self._lock = threading.Lock()

    def _key(self, labels: dict[str, str]) -> Labels:
        if set(labels) != set(self.labelnames):
            raise ValueError(f"{self.name}: expected labels {self.labelnames}, got {tuple(labels)}")
        return tuple(str(labels[n]) for n in self.labelnames)

    def header(self) -> list[str]:
        return [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} {self.kind}"]

    def samples(self) -> list[str]:
        raise NotImplementedError


class Counter(_Metric):
    kind = "counter"

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._values: dict[Labels, float] = {}

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        if amount < 0:
            raise ValueError("a counter only goes up")
        key = self._key(labels)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + amount

    def value(self, **labels: str) -> float:
        return self._values.get(self._key(labels), 0.0)

    def samples(self) -> list[str]:
        with self._lock:
            items = sorted(self._values.items())
        return [f"{self.name}{_fmt_labels(self.labelnames, k)} {_fmt_value(v)}" for k, v in items]


class Gauge(_Metric):
    kind = "gauge"

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._values: dict[Labels, float] = {}
        self._callback: Callable[[], dict[Labels, float] | float] | None = None

    def set(self, value: float, **labels: str) -> None:
        with self._lock:
            self._values[self._key(labels)] = float(value)

    def value(self, **labels: str) -> float:
        return self._current().get(self._key(labels), 0.0)

    def set_callback(self, fn: Callable[[], dict[Labels, float] | float]) -> None:
        """Read the value(s) at scrape time. fn returns a number (no labels) or {label tuple: value}."""
        self._callback = fn

    def _current(self) -> dict[Labels, float]:
        if self._callback is None:
            with self._lock:
                return dict(self._values)
        result = self._callback()
        return {(): float(result)} if isinstance(result, int | float) else dict(result)

    def samples(self) -> list[str]:
        try:
            items = sorted(self._current().items())
        except Exception as exc:  # noqa: BLE001 - a failing callback must not break the whole scrape
            log.warning(json.dumps({"event": "metric_callback_failed", "metric": self.name,
                                    "error": f"{type(exc).__name__}: {exc}"[:200]}))
            return []
        return [f"{self.name}{_fmt_labels(self.labelnames, k)} {_fmt_value(v)}" for k, v in items]


class Histogram(_Metric):
    kind = "histogram"

    def __init__(self, name: str, help_text: str, labelnames: Sequence[str] = (),
                 buckets: Iterable[float] = DEFAULT_BUCKETS) -> None:
        super().__init__(name, help_text, labelnames)
        self.buckets = tuple(sorted(buckets)) + (math.inf,)
        self._counts: dict[Labels, list[int]] = {}
        self._sums: dict[Labels, float] = {}

    def observe(self, value: float, **labels: str) -> None:
        key = self._key(labels)
        with self._lock:
            counts = self._counts.setdefault(key, [0] * len(self.buckets))
            for i, bound in enumerate(self.buckets):
                if value <= bound:
                    counts[i] += 1
            self._sums[key] = self._sums.get(key, 0.0) + value

    def count(self, **labels: str) -> int:
        counts = self._counts.get(self._key(labels))
        return counts[-1] if counts else 0

    def samples(self) -> list[str]:
        with self._lock:
            items = sorted((k, list(c), self._sums[k]) for k, c in self._counts.items())
        out = []
        for key, counts, total in items:
            for bound, n in zip(self.buckets, counts, strict=True):
                le = ("le", _fmt_value(bound))
                out.append(f"{self.name}_bucket{_fmt_labels(self.labelnames, key, le)} {n}")
            out.append(f"{self.name}_sum{_fmt_labels(self.labelnames, key)} {_fmt_value(total)}")
            out.append(f"{self.name}_count{_fmt_labels(self.labelnames, key)} {counts[-1]}")
        return out


class Registry:
    def __init__(self) -> None:
        self._metrics: dict[str, _Metric] = {}
        self._lock = threading.Lock()

    def get_or_create[M: _Metric](self, cls: type[M], name: str, help_text: str,
                                  labelnames: Sequence[str] = (), **kwargs) -> M:
        """Same name, same metric: importing a module twice (tests, reloads) never duplicates it."""
        with self._lock:
            existing = self._metrics.get(name)
            if existing is not None:
                if not isinstance(existing, cls) or existing.labelnames != tuple(labelnames):
                    raise ValueError(f"metric {name} already registered with a different type or labels")
                return existing
            metric = cls(name, help_text, labelnames, **kwargs)
            self._metrics[name] = metric
            return metric

    def get(self, name: str) -> _Metric | None:
        return self._metrics.get(name)

    def render(self) -> str:
        lines: list[str] = []
        for metric in sorted(self._metrics.values(), key=lambda m: m.name):
            lines += metric.header() + metric.samples()
        return "\n".join(lines) + "\n"


REGISTRY = Registry()


def counter(name: str, help_text: str, labelnames: Sequence[str] = ()) -> Counter:
    return REGISTRY.get_or_create(Counter, name, help_text, labelnames)


def gauge(name: str, help_text: str, labelnames: Sequence[str] = ()) -> Gauge:
    return REGISTRY.get_or_create(Gauge, name, help_text, labelnames)


def histogram(name: str, help_text: str, labelnames: Sequence[str] = (),
              buckets: Iterable[float] = DEFAULT_BUCKETS) -> Histogram:
    return REGISTRY.get_or_create(Histogram, name, help_text, labelnames, buckets=buckets)


class Cached:
    """Wrap an expensive read (SQL, Redis) so scrapes within `ttl_s` reuse the last result."""

    def __init__(self, fn: Callable[[], dict], ttl_s: float = 15.0, clock: Callable[[], float] | None = None) -> None:
        import time

        self.fn, self.ttl_s, self.clock = fn, ttl_s, clock or time.monotonic
        self._at: float | None = None
        self._value: dict = {}
        self._lock = threading.Lock()

    def __call__(self) -> dict:
        with self._lock:
            now = self.clock()
            if self._at is None or now - self._at >= self.ttl_s:
                self._value, self._at = self.fn(), now
            return self._value


# ---------- a tiny HTTP server for processes without an API ----------

PostRoute = Callable[[bytes, dict[str, str]], tuple[int, dict]]


def serve(port: int, host: str = "0.0.0.0", registry: Registry = REGISTRY,
          post_routes: dict[str, PostRoute] | None = None) -> ThreadingHTTPServer:
    """Serve GET /metrics and GET /health (and `post_routes`) on a daemon thread."""
    routes = post_routes or {}

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 - http.server's naming
            if self.path == "/metrics":
                self._reply(200, registry.render().encode(), CONTENT_TYPE)
            elif self.path == "/health":
                self._reply(200, b'{"status":"ok"}', "application/json")
            else:
                self._reply(404, b'{"detail":"not found"}', "application/json")

        def do_POST(self) -> None:  # noqa: N802
            route = routes.get(self.path)
            if route is None:
                self._reply(404, b'{"detail":"not found"}', "application/json")
                return
            length = min(int(self.headers.get("Content-Length") or 0), 1_000_000)
            try:
                status, payload = route(self.rfile.read(length), {k.lower(): v for k, v in self.headers.items()})
            except Exception as exc:  # noqa: BLE001
                log.exception("POST %s failed", self.path)
                status, payload = 500, {"detail": type(exc).__name__}
            self._reply(status, json.dumps(payload).encode(), "application/json")

        def log_message(self, *args) -> None:  # scrapes every 15 s would flood the log
            return

    server = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=server.serve_forever, name=f"metrics-{port}", daemon=True).start()
    log.info(json.dumps({"event": "metrics_server_started", "port": port}))
    return server
