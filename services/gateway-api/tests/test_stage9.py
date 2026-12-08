"""Stage 9: /metrics, correlation ids, ops gauges (dead letters, RBI deadlines) and the
Alertmanager -> email webhook. Fakes only: fakeredis, fake bank / ml / LLM, a recording sender."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from app.alert_webhook import make_route, render
from app.notify import Alerter
from app.observability import register_ops_gauges
from riq_notify.notifier import Notifier
from riq_notify.senders import AllowlistSender
from riq_pipeline.logjson import JsonFormatter

from tests.conftest import file
from tests.test_stage6 import CountingLLM, Recorder, drain, stack

TOKEN = "t" * 32
FIRING = {"status": "firing", "externalURL": "http://alertmanager:9093",
          "commonLabels": {"alertname": "DeadLetterNotEmpty", "severity": "critical"},
          "alerts": [{"status": "firing", "startsAt": "2026-11-30T10:00:00Z",
                      "labels": {"alertname": "DeadLetterNotEmpty", "severity": "critical"},
                      "annotations": {"summary": "1 item(s) on the pipeline dead-letter list",
                                      "runbook": "docs/runbooks/dead-letter.md"}}]}


def sample(text: str, series: str) -> float | None:
    for line in text.splitlines():
        if line.startswith(series + " "):
            return float(line.rsplit(" ", 1)[1])
    return None


def test_metrics_endpoint_counts_requests_by_route_and_returns_the_correlation_id(db, test_db) -> None:
    with stack(test_db) as (client, queue, rt, sender, _, _):
        resp = file(client)
        case_id = resp.json()["case_id"]
        assert resp.headers["X-Correlation-ID"] == case_id
        drain(rt)
        assert client.get(f"/v1/cases/{case_id}").headers.get("X-Correlation-ID") == case_id  # 401, still tagged
        text = client.get("/metrics").text
        route = 'riq_http_requests_total{service="gateway-api",method="POST",route="/v1/complaints",status="202"}'
        assert sample(text, route) >= 1
        assert 'route="/v1/cases/{case_id}"' in text and "RIQ-" not in text.split("riq_cases_open")[0].split(
            "riq_http_requests_total")[-1]                    # route templates, never raw ids
        assert sample(text, 'riq_jobs_total{outcome="done"}') >= 1
        assert sample(text, "riq_cases_open") == 1 and sample(text, "riq_rbi_deadline_breaches") == 0
        assert sample(text, 'riq_queue_jobs{state="ready"}') == 0


def test_dead_letter_and_rbi_breach_show_up_in_the_ops_gauges(db, test_db) -> None:
    with stack(test_db, llm=CountingLLM(always=RuntimeError("provider down")), max_attempts=1) as (
            client, queue, rt, sender, _, _):
        old, fresh = file(client, "idem-old-0001").json()["case_id"], file(client, "idem-new-0001").json()["case_id"]
        assert sorted(drain(rt)) == ["dead", "done"]  # the second is a duplicate: no LLM call, so it finishes
        with client.app.state.repo.pool.connection() as conn:
            conn.execute("UPDATE riq.cases SET created_at = now() - interval '31 days' WHERE case_id = %s", (old,))
            conn.execute("UPDATE riq.cases SET created_at = now() - interval '26 days' WHERE case_id = %s",
                         (fresh,))
        register_ops_gauges(client.app.state.repo, queue, ttl_s=0)  # no 15 s cache in the test
        text = client.get("/metrics").text
        assert sample(text, 'riq_dead_letter_size{queue="pipeline"}') == 1
        assert sample(text, "riq_rbi_deadline_breaches") == 1 and sample(text, "riq_rbi_deadline_at_risk") == 1
        assert sample(text, "riq_oldest_open_case_age_days") > 30


def test_alert_webhook_turns_a_firing_alert_into_one_allowlisted_email() -> None:
    rec = Recorder()
    notifier = Notifier({"email": AllowlistSender(rec, ["ops@example.org"]), "telegram": rec},
                        base_delay_s=0, sleep=lambda _: None)
    route = make_route(Alerter(notifier, "ops@example.org"), TOKEN)
    body = json.dumps(FIRING).encode()
    assert route(body, {})[0] == 401
    assert route(body, {"authorization": "Bearer wrong"})[0] == 401
    assert route(b"not json", {"authorization": f"Bearer {TOKEN}"})[0] == 400
    assert route(body, {"authorization": f"Bearer {TOKEN}"}) == (200, {"delivery": "sent"})
    [mail] = rec.sent
    assert mail.subject == "[ResolveIQ] FIRING: DeadLetterNotEmpty (1)"
    assert "Runbook: docs/runbooks/dead-letter.md" in mail.body


def test_alert_webhook_refuses_everything_without_a_token_and_respects_the_allowlist() -> None:
    rec = Recorder()
    notifier = Notifier({"email": AllowlistSender(rec, ["ops@example.org"]), "telegram": rec},
                        base_delay_s=0, sleep=lambda _: None)
    assert make_route(Alerter(notifier, "ops@example.org"), "")(b"{}", {"authorization": "Bearer "})[0] == 401
    stranger = make_route(Alerter(notifier, "stranger@example.com"), TOKEN)
    assert stranger(json.dumps(FIRING).encode(), {"authorization": f"Bearer {TOKEN}"}) == (200, {"delivery": "blocked"})
    assert rec.sent == []


def test_resolved_alerts_say_so() -> None:
    payload = {**FIRING, "status": "resolved", "alerts": [{**FIRING["alerts"][0], "status": "resolved"}]}
    assert render(payload)[0].startswith("[ResolveIQ] RESOLVED: DeadLetterNotEmpty")


def test_worker_log_lines_carry_the_case_id(db, test_db, caplog) -> None:
    caplog.set_level(logging.INFO)
    with stack(test_db) as (client, queue, rt, sender, _, _):
        case_id = file(client).json()["case_id"]
        drain(rt)
    fmt = JsonFormatter("pipeline-worker")
    lines = [json.loads(fmt.format(r)) for r in caplog.records if r.name == "riq.worker"]
    done = [line for line in lines if line.get("event") == "job_done"]
    assert done and done[0]["correlation_id"] == case_id


def test_helm_chart_carries_the_same_backup_script_as_compose() -> None:
    repo = Path(__file__).resolve().parents[3]
    chart_copy = repo / "deploy" / "helm" / "resolveiq" / "files" / "pg_backup.sh"
    original = repo / "scripts" / "backup" / "pg_backup.sh"
    assert chart_copy.read_text() == original.read_text(), "cp scripts/backup/pg_backup.sh deploy/helm/resolveiq/files/"


def test_helm_install_gives_the_backup_claim_a_pod_so_it_can_bind() -> None:
    # kind binds a volume only once a pod uses it, and `helm --wait` waits for every claim.
    # The CronJob first runs at 02:00, so the bootstrap Job has to mount the claim too.
    templates = Path(__file__).resolve().parents[3] / "deploy" / "helm" / "resolveiq" / "templates"
    job = (templates / "bootstrap-job.yaml").read_text()
    assert "claimName: postgres-backups" in job
    assert "if .Values.backup.enabled" in job, "no claim exists when backups are off"
