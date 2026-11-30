"""Stage 6: the queue runs each case once, resumes after a crash, dead-letters with an alert,
and an approval sends the customer one email through the outbox. Fakes only: fakeredis,
fake bank / ml / LLM, and a recording sender (nothing is sent)."""

from __future__ import annotations

from contextlib import contextmanager

import fakeredis
import pytest
from app.main import create_app
from app.notify import OutboxSender
from app.runner import Pipeline
from app.worker import build_runtime, tick
from fastapi.testclient import TestClient
from riq_notify.models import Delivery, mask
from riq_notify.notifier import Notifier
from riq_notify.senders import AllowlistSender, TransientSendError
from riq_pipeline.bank_client import BankUnavailable
from riq_pipeline.jobqueue import JobQueue
from riq_pipeline.reliability import CircuitBreaker, RetryingBank, RetryPolicy

from tests.conftest import GOOD_DRAFT, FakeBank, FakeLLM, FakeML, file, login, settings_for

ME = "me@example.org"


class Recorder:
    name = "recorder"

    def __init__(self, fail_times: int = 0) -> None:
        self.sent, self.fail_times = [], fail_times

    def send(self, n):
        if self.fail_times:
            self.fail_times -= 1
            raise TransientSendError("smtp 421")
        self.sent.append(n)
        return Delivery(status="sent", channel=n.channel, to=mask(n.to), sender=self.name)


class CountingLLM(FakeLLM):
    def __init__(self, fail_first: int = 0, always: Exception | None = None) -> None:
        super().__init__(GOOD_DRAFT)
        self.calls, self.fail_first, self.always = 0, fail_first, always

    def ask(self, system, text, schema, context=""):
        self.calls += 1
        if self.always:
            raise self.always
        if self.calls <= self.fail_first:
            raise RuntimeError("worker killed mid-draft")
        return super().ask(system, text, schema, context)


class CountingML(FakeML):
    def __init__(self) -> None:
        self.classified = 0

    def classify(self, text):
        self.classified += 1
        return super().classify(text)


@contextmanager
def stack(test_db, llm=None, bank=None, ml=None, max_attempts=3, sender=None, contact=ME):
    r = fakeredis.FakeRedis(decode_responses=True)
    queue = JobQueue(r, "pipeline", max_attempts=max_attempts, lease_s=60,
                     retry=RetryPolicy(attempts=max_attempts, base_delay_s=0.0, max_delay_s=0.0, jitter=False))
    llm, ml = llm or CountingLLM(), ml or CountingML()

    def factory(settings, repo, checkpointer):
        return Pipeline(repo, bank or FakeBank(), ml, llm, checkpointer)

    sender = sender or Recorder()
    notifier = Notifier({"email": sender, "telegram": sender}, base_delay_s=0, sleep=lambda _: None)
    with TestClient(create_app(settings_for(test_db), factory, queue_factory=lambda s: queue)) as client:
        rt = build_runtime(client.app.state.repo, client.app.state.pipeline, queue, notifier, lambda cid: contact)
        yield client, queue, rt, sender, llm, ml


@pytest.fixture(autouse=True)
def alert_to(monkeypatch):
    monkeypatch.setenv("ALERT_EMAIL", "ops@example.org")


def drain(rt, n=10):
    return [o for o in (tick(rt, block_s=0) for _ in range(n)) if o]


def test_complaint_is_queued_and_processed_once(db, test_db) -> None:
    with stack(test_db) as (client, queue, rt, _, llm, ml):
        first = file(client, key="same-key-0001")
        again = file(client, key="same-key-0001")
        case_id = first.json()["case_id"]
        assert first.status_code == again.status_code == 202 and again.json()["duplicate_request"]
        assert client.app.state.repo.get(case_id)["status"] == "received"
        assert queue.stats()["ready"] == 1                      # one job, not two
        assert drain(rt) == ["done"]
        # a duplicate delivery of the same job (e.g. redelivered after a lost ack) is skipped
        job_id = queue.r.get(queue._k("key", f"case:{case_id}"))
        queue.r.lpush(queue._k("ready"), job_id)
        assert drain(rt) == ["skipped"]
        # and even a brand-new job for the case leaves a paused case alone
        queue.enqueue({"case_id": case_id})
        assert drain(rt) == ["done"]
        assert (ml.classified, llm.calls) == (1, 1)
        assert client.app.state.repo.get(case_id)["status"] == "awaiting_approval"


def test_crashed_run_resumes_from_its_checkpoint(db, test_db) -> None:
    with stack(test_db, llm=CountingLLM(fail_first=1)) as (client, queue, rt, _, llm, ml):
        case_id = file(client).json()["case_id"]
        assert drain(rt) == ["retry", "done"]
        assert ml.classified == 1                               # classify was not run again
        assert client.app.state.repo.get(case_id)["status"] == "awaiting_approval"


def test_failing_job_is_dead_lettered_with_an_alert(db, test_db) -> None:
    with stack(test_db, llm=CountingLLM(always=RuntimeError("provider exploded")), max_attempts=2) as (
            client, queue, rt, sender, _, _):
        case_id = file(client).json()["case_id"]
        assert drain(rt) == ["retry", "dead"]
        assert queue.stats()["dead"] == 1
        case = client.app.state.repo.get(case_id)
        assert case["status"] == "needs_human" and "dead-lettered" in case["needs_human_reasons"][0]
        [alert] = sender.sent
        assert alert.to == "ops@example.org" and case_id in alert.subject and "RuntimeError" in alert.body
        assert "freshmart" not in alert.body                    # no complaint text in alerts


def test_approval_sends_the_customer_one_email(db, test_db) -> None:
    with stack(test_db) as (client, queue, rt, sender, _, _):
        case_id = file(client).json()["case_id"]
        drain(rt)
        headers = login(client)
        assert client.post(f"/v1/cases/{case_id}/approve", headers=headers).json()["status"] == "approved"
        assert client.post(f"/v1/cases/{case_id}/approve", headers=headers).status_code == 409
        repo = client.app.state.repo
        assert [r["status"] for r in repo.outbox_rows(case_id, "customer_reply")] == ["pending"]
        drain(rt, 3)
        [mail] = sender.sent
        assert mail.to == ME and case_id in mail.subject and "Rs 12,700.00" in mail.body
        assert [(r["status"], r["attempts"]) for r in repo.outbox_rows(case_id, "customer_reply")] == [("sent", 1)]
        drain(rt, 3)
        assert len(sender.sent) == 1                            # never sent twice


def test_test_mode_blocks_customers_not_on_the_allowlist(db, test_db) -> None:
    rec = Recorder()
    with stack(test_db, sender=AllowlistSender(rec, [ME]), contact="stranger@example.com") as (
            client, queue, rt, _, _, _):
        case_id = file(client).json()["case_id"]
        drain(rt)
        client.post(f"/v1/cases/{case_id}/approve", headers=login(client))
        drain(rt, 2)
        assert rec.sent == []
        assert client.app.state.repo.outbox_rows(case_id, "customer_reply")[0]["status"] == "blocked"


def test_outbox_retries_then_dead_letters_with_an_alert(db, test_db) -> None:
    with stack(test_db) as (client, queue, rt, sender, _, _):
        case_id = file(client).json()["case_id"]
        drain(rt)
        client.post(f"/v1/cases/{case_id}/approve", headers=login(client))
        flaky = Notifier({"email": Recorder(fail_times=99), "telegram": Recorder()}, attempts=1,
                         sleep=lambda _: None)
        outbox = OutboxSender(client.app.state.repo, flaky, lambda cid: ME, rt.outbox.alerter,
                              max_attempts=2, base_delay_s=0)
        assert [r["status"] for r in outbox.run_once() if r["kind"] == "customer_reply"] == ["retry"]
        assert [r["status"] for r in outbox.run_once() if r["kind"] == "customer_reply"] == ["dead"]
        assert client.app.state.repo.outbox_rows(case_id, "customer_reply")[0]["status"] == "dead"
        assert [a.to for a in sender.sent] == ["ops@example.org"]


class DownBank(FakeBank):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def get_customer(self, customer_id):
        self.calls += 1
        raise BankUnavailable("mock bank error 503")

    get_transaction = get_customer


def test_bank_down_retries_then_breaker_skips_it(db, test_db) -> None:
    down = DownBank()
    bank = RetryingBank(down, RetryPolicy(attempts=3, base_delay_s=0), sleep=lambda _: None,
                        breaker=CircuitBreaker("bank", failure_threshold=1, reset_after_s=60))
    with stack(test_db, bank=bank) as (client, queue, rt, _, llm, _):
        a = file(client, key="bank-down-0001").json()["case_id"]
        b = file(client, key="bank-down-0002", text="Second complaint: my UPI payment of Rs 500 failed "
                 "on 21 Nov 2026 but money was debited.", txn_ref=None).json()["case_id"]
        drain(rt)
        assert down.calls == 3 and bank.breaker.state == "open"  # 3 tries for the first case, 0 for the second
        for case_id in (a, b):
            case = client.app.state.repo.get(case_id)
            assert case["status"] == "needs_human"
            assert any("bank unavailable" in r for r in case["needs_human_reasons"])
        assert llm.calls == 0


def test_dedup_only_compares_with_cases_filed_earlier(db, test_db) -> None:
    """With a queue, the re-filing exists before the original runs; the original must not be its duplicate."""
    with stack(test_db) as (client, queue, rt, _, _, _):
        first = file(client, key="refile-0001").json()["case_id"]
        second = file(client, key="refile-0002").json()["case_id"]
        drain(rt)
        repo = client.app.state.repo
        assert repo.get(first)["status"] == "awaiting_approval"
        assert repo.get(second)["needs_human_reasons"] == [f"exact duplicate of {first}"]
