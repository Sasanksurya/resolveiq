from __future__ import annotations

import random
import time

import pytest
from pydantic import BaseModel
from riq_pipeline.bank_client import BankNotFound, BankUnavailable
from riq_pipeline.llm import LLMChain, LLMFailed, ManualReplyNeeded
from riq_pipeline.redact import RedactedText
from riq_pipeline.reliability import (
    BreakerLLM,
    CircuitBreaker,
    CircuitOpen,
    RetryingBank,
    RetryPolicy,
    call_with_timeout,
    retry,
)


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


# ---------------------------------------------------------------- retry


def test_backoff_doubles_up_to_the_cap_without_jitter() -> None:
    p = RetryPolicy(attempts=6, base_delay_s=0.5, max_delay_s=3.0, jitter=False)
    assert [p.delay(n) for n in range(1, 6)] == [0.5, 1.0, 2.0, 3.0, 3.0]


def test_full_jitter_stays_between_zero_and_the_cap() -> None:
    p, rng = RetryPolicy(base_delay_s=1.0, max_delay_s=4.0), random.Random(0)
    assert all(0 <= p.delay(3, rng) <= 4.0 for _ in range(200))


def test_retry_succeeds_after_failures_and_reports_waits() -> None:
    calls, waits, notes = [], [], []

    def flaky() -> str:
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("blip")
        return "ok"

    out = retry(flaky, RetryPolicy(attempts=3, jitter=False), (ConnectionError,), sleep=waits.append,
                on_retry=lambda a, e, w: notes.append(a))
    assert out == "ok" and len(calls) == 3 and waits == [0.5, 1.0] and notes == [1, 2]


def test_retry_gives_up_and_does_not_retry_other_errors() -> None:
    with pytest.raises(ConnectionError):
        retry(lambda: (_ for _ in ()).throw(ConnectionError("down")), RetryPolicy(attempts=2), (ConnectionError,),
              sleep=lambda _: None)
    calls = []

    def wrong() -> None:
        calls.append(1)
        raise ValueError("bad input")

    with pytest.raises(ValueError):
        retry(wrong, RetryPolicy(attempts=5), (ConnectionError,), sleep=lambda _: None)
    assert len(calls) == 1


# ---------------------------------------------------------------- circuit breaker


def test_breaker_opens_after_threshold_then_half_opens_and_closes() -> None:
    clock = Clock()
    b = CircuitBreaker("x", failure_threshold=2, reset_after_s=30, clock=clock)
    for _ in range(2):
        b.record_failure()
    assert b.state == "open" and not b.allow()
    clock.t = 30
    assert b.state == "half_open" and b.allow()
    assert not b.allow()  # only one trial at a time
    b.record_success()
    assert b.state == "closed" and b.allow()


def test_failed_trial_reopens_for_a_full_cool_down() -> None:
    clock = Clock()
    b = CircuitBreaker("x", failure_threshold=1, reset_after_s=10, clock=clock)
    b.record_failure()
    clock.t = 10
    assert b.allow()
    b.record_failure()
    clock.t = 15
    assert b.state == "open"
    clock.t = 20
    assert b.state == "half_open"


def test_breaker_call_raises_circuit_open_without_calling() -> None:
    b = CircuitBreaker("x", failure_threshold=1, clock=Clock())
    with pytest.raises(RuntimeError):
        b.call(lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    called = []
    with pytest.raises(CircuitOpen):
        b.call(lambda: called.append(1))
    assert not called


def test_success_resets_the_failure_count() -> None:
    b = CircuitBreaker("x", failure_threshold=2, clock=Clock())
    b.record_failure()
    b.record_success()
    b.record_failure()
    assert b.state == "closed"


# ---------------------------------------------------------------- timeout


def test_call_with_timeout() -> None:
    assert call_with_timeout(lambda: 42, 1.0) == 42
    with pytest.raises(TimeoutError):
        call_with_timeout(lambda: time.sleep(0.5), 0.05)


# ---------------------------------------------------------------- LLM chain with breakers


class Answer(BaseModel):
    text: str


class FakeModel:
    def __init__(self, name: str, fail: bool = False) -> None:
        self.name, self.fail, self.calls = name, fail, 0

    def ask(self, system, complaint, schema, context=""):
        self.calls += 1
        if self.fail:
            raise LLMFailed(f"{self.name}: down")
        return schema(text=self.name)


def test_open_breaker_skips_a_dead_model_without_calling_it() -> None:
    groq, ollama = FakeModel("groq", fail=True), FakeModel("ollama/qwen2.5:3b")
    clock = Clock()
    chain = LLMChain([BreakerLLM(groq, CircuitBreaker("g", 2, 60, clock)), BreakerLLM(ollama)])
    for _ in range(4):
        assert chain.ask("s", RedactedText("c"), Answer).text == "ollama/qwen2.5:3b"
    assert groq.calls == 2 and chain.last_model == "ollama/qwen2.5:3b"  # calls 3 and 4 skipped groq
    clock.t = 60
    groq.fail = False
    assert chain.ask("s", RedactedText("c"), Answer).text == "groq"  # half-open trial succeeds


def test_all_models_failing_still_means_manual_reply() -> None:
    chain = LLMChain([BreakerLLM(FakeModel("a", True)), BreakerLLM(FakeModel("b", True))])
    with pytest.raises(ManualReplyNeeded):
        chain.ask("s", RedactedText("c"), Answer)


def test_from_env_wraps_every_model_including_ollama(monkeypatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_not_real")
    monkeypatch.setenv("OLLAMA_ENABLED", "1")
    chain = LLMChain.from_env()
    assert len(chain.models) == 3 and all(isinstance(m, BreakerLLM) for m in chain.models)
    assert chain.models[-1].name.startswith("ollama/")


# ---------------------------------------------------------------- bank retries


class FlakyBank:
    def __init__(self, failures: int, error=BankUnavailable) -> None:
        self.failures, self.error, self.calls = failures, error, 0

    def get_customer(self, customer_id):
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error("bank blip")
        return {"id": customer_id}

    def iter_transactions(self, account_id):
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error("bank blip")
        yield from [1, 2, 3]


def test_bank_is_retried_on_unavailable_only() -> None:
    bank = RetryingBank(FlakyBank(2), RetryPolicy(attempts=3), sleep=lambda _: None)
    assert bank.get_customer(7) == {"id": 7}
    not_found = FlakyBank(1, BankNotFound)
    with pytest.raises(BankNotFound):
        RetryingBank(not_found, sleep=lambda _: None).get_customer(7)
    assert not_found.calls == 1


def test_bank_transaction_pages_restart_cleanly_after_a_failure() -> None:
    bank = RetryingBank(FlakyBank(1), RetryPolicy(attempts=2), sleep=lambda _: None)
    assert list(bank.iter_transactions(1)) == [1, 2, 3]


def test_bank_breaker_opens_after_repeated_outages_and_skips_the_bank() -> None:
    clock = Clock()
    down = FlakyBank(10**6)
    bank = RetryingBank(down, RetryPolicy(attempts=2), sleep=lambda _: None,
                        breaker=CircuitBreaker("bank", failure_threshold=2, reset_after_s=30, clock=clock))
    for _ in range(2):
        with pytest.raises(BankUnavailable):
            bank.get_customer(7)
    assert down.calls == 4 and bank.breaker.state == "open"       # 2 calls x 2 tries each
    with pytest.raises(BankUnavailable, match="circuit open"):
        bank.get_customer(7)
    assert down.calls == 4                                        # skipped: no call reached the bank
    clock.t += 30                                                 # half-open: one trial call
    down.failures = 0
    assert bank.get_customer(7) == {"id": 7} and bank.breaker.state == "closed"


def test_bank_not_found_counts_as_the_bank_being_up() -> None:
    bank = RetryingBank(FlakyBank(10**6, BankNotFound), sleep=lambda _: None,
                        breaker=CircuitBreaker("bank", failure_threshold=1))
    for _ in range(3):
        with pytest.raises(BankNotFound):
            bank.get_customer(7)
    assert bank.breaker.state == "closed"
