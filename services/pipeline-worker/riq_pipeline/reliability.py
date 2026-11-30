"""Reliability building blocks: retries with backoff, a circuit breaker, timeouts,
and wrappers that apply them to the LLM chain and the bank client.

* retry(): try again on errors you name, waiting longer each time
  (exponential backoff with "full jitter", so many workers don't retry in step).
* CircuitBreaker: after N failures in a row a dependency is "open" (skipped at
  once) for a cool-down, then "half-open" (one trial call); success closes it.
* call_with_timeout(): give up waiting after a deadline. Python can't kill a
  thread, so the call keeps running in the background; use it only for calls
  that are safe to abandon (reads), and prefer a client-level timeout.
* BreakerLLM: one model in the LLM chain behind a breaker, so a dead provider is
  skipped in microseconds instead of costing two timeouts per complaint.
* RetryingBank: the read-only bank client, retried on BankUnavailable only, behind a breaker.

Everything takes its clock / sleep / random source as arguments so tests run
instantly and deterministically.
"""

from __future__ import annotations

import json
import logging
import os
import random
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

from riq_pipeline.llm import LLMFailed, StructuredLLM
from riq_pipeline.metrics import counter, gauge
from riq_pipeline.redact import RedactedText

log = logging.getLogger(__name__)


# ---------- retries ----------


@dataclass(frozen=True)
class RetryPolicy:
    attempts: int = 3          # total tries, including the first
    base_delay_s: float = 0.5
    max_delay_s: float = 8.0
    jitter: bool = True

    def delay(self, failed_attempts: int, rng: random.Random | None = None) -> float:
        """Wait before the next try after `failed_attempts` failures (1, 2, ...)."""
        cap = min(self.max_delay_s, self.base_delay_s * 2 ** (failed_attempts - 1))
        return (rng or random).uniform(0, cap) if self.jitter else cap


def retry[T](fn: Callable[[], T], policy: RetryPolicy = RetryPolicy(),
             retry_on: tuple[type[BaseException], ...] = (Exception,),
             sleep: Callable[[float], None] = time.sleep, rng: random.Random | None = None,
             on_retry: Callable[[int, BaseException, float], None] | None = None) -> T:
    """Call fn; on a `retry_on` error wait and try again, up to policy.attempts tries."""
    for attempt in range(1, policy.attempts + 1):
        try:
            return fn()
        except retry_on as exc:
            if attempt == policy.attempts:
                raise
            wait = policy.delay(attempt, rng)
            if on_retry:
                on_retry(attempt, exc, wait)
            sleep(wait)
    raise AssertionError("unreachable")  # pragma: no cover


# ---------- circuit breaker ----------

State = Literal["closed", "open", "half_open"]
STATE_VALUE = {"closed": 0, "half_open": 1, "open": 2}
_breakers: weakref.WeakSet = weakref.WeakSet()
BREAKER_OPENS = counter("riq_circuit_breaker_opens_total", "Times a circuit breaker opened", ["breaker"])


def _breaker_states() -> dict[tuple[str, ...], float]:
    """Worst state per breaker name (two BreakerLLMs for one model count as one)."""
    states: dict[tuple[str, ...], float] = {}
    for b in list(_breakers):
        key = (b.name,)
        states[key] = max(states.get(key, 0), STATE_VALUE[b.state])
    return states


gauge("riq_circuit_breaker_state", "Circuit breaker state: 0 closed, 1 half-open, 2 open",
      ["breaker"]).set_callback(_breaker_states)


class CircuitOpen(Exception):
    """The breaker is open: the dependency is being skipped for now."""


class CircuitBreaker:
    def __init__(self, name: str, failure_threshold: int = 3, reset_after_s: float = 60.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be at least 1")
        self.name, self.failure_threshold, self.reset_after_s, self.clock = name, failure_threshold, reset_after_s, clock
        self._failures = 0
        self._opened_at: float | None = None
        self._trial_running = False
        self._lock = threading.Lock()
        _breakers.add(self)

    @property
    def state(self) -> State:
        if self._opened_at is None:
            return "closed"
        return "half_open" if self.clock() - self._opened_at >= self.reset_after_s else "open"

    def allow(self) -> bool:
        """May a call go ahead? In half-open state only one trial call at a time."""
        with self._lock:
            state = self.state
            if state == "closed":
                return True
            if state == "half_open" and not self._trial_running:
                self._trial_running = True
                return True
            return False

    def record_success(self) -> None:
        with self._lock:
            if self._opened_at is not None:
                log.info(json.dumps({"event": "breaker_closed", "breaker": self.name}))
            self._failures, self._opened_at, self._trial_running = 0, None, False

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            reopen = self._trial_running  # the half-open trial failed: open again for a full cool-down
            self._trial_running = False
            if reopen or self._failures >= self.failure_threshold:
                if self._opened_at is None or reopen:
                    log.warning(json.dumps({"event": "breaker_open", "breaker": self.name,
                                            "failures": self._failures}))
                    BREAKER_OPENS.inc(breaker=self.name)
                self._opened_at = self.clock()

    def call[T](self, fn: Callable[[], T]) -> T:
        if not self.allow():
            raise CircuitOpen(f"{self.name}: circuit open")
        try:
            result = fn()
        except Exception:
            self.record_failure()
            raise
        self.record_success()
        return result


# ---------- timeouts ----------

_timeout_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="riq-timeout")


def call_with_timeout[T](fn: Callable[[], T], timeout_s: float) -> T:
    """Return fn()'s result, or raise TimeoutError after timeout_s (fn keeps running)."""
    future = _timeout_pool.submit(fn)
    try:
        return future.result(timeout=timeout_s)
    except FutureTimeout as exc:
        raise TimeoutError(f"gave up after {timeout_s} s") from exc


# ---------- applied to the LLM chain ----------


def breaker_settings() -> tuple[int, float]:
    return (int(os.environ.get("LLM_BREAKER_FAILURES") or 3),
            float(os.environ.get("LLM_BREAKER_RESET_S") or 60))


class BreakerLLM:
    """A model in the LLM chain behind a circuit breaker. Same name, so audit logs don't change."""

    def __init__(self, inner: StructuredLLM, breaker: CircuitBreaker | None = None) -> None:
        self.inner = inner
        self.name = inner.name
        failures, reset_s = breaker_settings()
        self.breaker = breaker or CircuitBreaker(f"llm:{inner.name}", failures, reset_s)

    def ask[M: BaseModel](self, system: str, complaint: RedactedText, schema: type[M],
                          context: str = "") -> M:
        if not self.breaker.allow():
            raise LLMFailed(f"{self.name}: skipped, circuit open after repeated failures")
        try:
            answer = self.inner.ask(system, complaint, schema, context)
        except LLMFailed:
            self.breaker.record_failure()
            raise
        self.breaker.record_success()
        return answer


# ---------- applied to the bank client ----------


def bank_breaker_settings() -> tuple[int, float]:
    return (int(os.environ.get("BANK_BREAKER_FAILURES") or 3),
            float(os.environ.get("BANK_BREAKER_RESET_S") or 30))


class RetryingBank:
    """The bank client with retries on temporary errors (BankUnavailable) only, behind a circuit breaker.

    BankNotFound and BankBadResponse are real answers and are never retried (and count as the
    bank being up). A call that still fails after its retries counts as one breaker failure; after
    BANK_BREAKER_FAILURES such calls in a row the bank is skipped (BankUnavailable at once) for
    BANK_BREAKER_RESET_S seconds, so a dead bank costs microseconds per case, not seconds of retries.
    """

    def __init__(self, client, policy: RetryPolicy = RetryPolicy(),
                 sleep: Callable[[float], None] = time.sleep, breaker: CircuitBreaker | None = None) -> None:
        from riq_pipeline.bank_client import BankUnavailable

        self.client, self.policy, self.sleep = client, policy, sleep
        self._unavailable = BankUnavailable
        self._retry_on = (BankUnavailable,)
        self.breaker = breaker or CircuitBreaker("bank", *bank_breaker_settings())

    def _call[T](self, what: str, fn: Callable[[], T]) -> T:
        def note(attempt: int, exc: BaseException, wait: float) -> None:
            log.warning(json.dumps({"event": "bank_retry", "call": what, "attempt": attempt,
                                    "wait_s": round(wait, 2), "error": str(exc)[:200]}))

        if not self.breaker.allow():
            log.warning(json.dumps({"event": "bank_skipped_circuit_open", "call": what}))
            raise self._unavailable(f"bank skipped: circuit open after repeated failures ({what})")
        try:
            result = retry(fn, self.policy, self._retry_on, self.sleep, on_retry=note)
        except self._unavailable:
            self.breaker.record_failure()
            raise
        except Exception:
            self.breaker.record_success()  # a real answer (not found, bad request): the bank is up
            raise
        self.breaker.record_success()
        return result

    def get_customer(self, customer_id: int):
        return self._call("get_customer", lambda: self.client.get_customer(customer_id))

    def get_contact(self, customer_id: int) -> str | None:
        return self._call("get_contact", lambda: self.client.get_contact(customer_id))

    def get_transaction(self, txn_ref: str):
        return self._call("get_transaction", lambda: self.client.get_transaction(txn_ref))

    def iter_transactions(self, account_id: int) -> Iterator:
        # Pages are fetched lazily; materialise inside the retry so a mid-way failure restarts cleanly.
        return iter(self._call("iter_transactions", lambda: list(self.client.iter_transactions(account_id))))

    def close(self) -> None:
        if hasattr(self.client, "close"):
            self.client.close()
