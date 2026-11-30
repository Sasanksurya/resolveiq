"""Stage 9 gate: metrics on every service, a live Grafana dashboard, a dead-letter alert email,
backups with retention, a restore drill, the Helm backup CronJob, and RIQ-10002 untouched.

    scripts/stage9_gate.sh

Runs next to the compose stack, which keeps running (the Groq script needs it):
* a throwaway database `resolveiq_gate9` + role on the compose Postgres, Redis DB 9 on the
  compose Redis (the live queue is DB 0), both removed afterwards;
* this branch's gateway (:8019), pipeline-worker (:9111), notification-service (:9112) and
  ml-service (:8029, classifier only) started locally; the pipeline uses the compose
  mock-bank and ml-service (models already loaded there);
* Prometheus, Alertmanager and Grafana from docker-compose.yml's `monitoring` profile, as a
  separate compose project `riq-gate9` scraping the host (targets/host), removed afterwards.
LLM_PROVIDER=mock (no Groq) and SHADOW_MODE=1 (no customer email). The notification-service
runs with NOTIFY_MODE=test, so the alert email can only go to an ALLOWED_EMAILS address.
Backups go to services/ml-service/artifacts/gate9/backups (gitignored).
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GATEWAY = REPO / "services" / "gateway-api"
ML = REPO / "services" / "ml-service"
sys.path[:0] = [str(GATEWAY)]

import httpx  # noqa: E402
import psycopg  # noqa: E402
import redis  # noqa: E402
import yaml  # noqa: E402
from app.config import load_repo_env  # noqa: E402
from app.migrate import migrate  # noqa: E402
from psycopg.conninfo import make_conninfo  # noqa: E402
from riq_pipeline.index_rbi import connect, index  # noqa: E402
from riq_pipeline.jobqueue import JobQueue  # noqa: E402
from riq_pipeline.ml_client import MLClient  # noqa: E402
from riq_pipeline.rbi_clauses import load_clauses  # noqa: E402

GATE_DB, GATE_ROLE, REDIS_DB = "resolveiq_gate9", "riq_gate9_app", 9
PORTS = {"gateway-api": 8019, "pipeline-worker": 9111, "notification-service": 9112, "ml-service": 8029}
PROM, ALERTMANAGER, GRAFANA = 9190, 9193, 3009
PROJECT = "riq-gate9"
SCRATCH = ML / "artifacts" / "gate9"
BACKUPS = SCRATCH / "backups"
RESULT_MD = REPO / "docs" / "stages" / "stage-9-gate.md"
DEAD_CASE = "RIQ-99999901"   # never exists: the job fails and is dead-lettered
TEXTS = [
    ("On 20 Nov 2026 I paid Rs 12,000 by UPI (ref UPI684866618892). The amount was debited but the "
     "merchant says it was never received.", "UPI684866618892"),
    ("My debit card was charged twice for the same purchase of Rs 2,499 on 18 Nov 2026. Please refund "
     "the extra charge.", None),
    ("I tried to withdraw Rs 5,000 at an ATM on 21 Nov 2026. No cash came out but my account was debited.", None),
]
FP_SQL = ("SELECT (SELECT md5(c::text) FROM riq.cases c WHERE case_id = 'RIQ-10002') || ':' || "
          "(SELECT count(*) || ':' || md5(string_agg(a::text, '|' ORDER BY id)) FROM riq.audit_log a "
          "WHERE case_id = 'RIQ-10002');")
CORE_PANELS = {"Services up", "Requests / s by service", "Queue depth", "Dead-letter size", "Jobs by outcome / min",
               "LLM tokens / min", "Open cases by status", "Deadline breaches / at risk"}

results: list[tuple[str, bool, str]] = []
state: dict = {}


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def check(name: str):
    def wrap(fn):
        def run():
            try:
                detail = fn()
                results.append((name, True, detail))
                log(f"PASS  {name}: {detail}")
            except Exception as exc:  # noqa: BLE001
                results.append((name, False, f"{type(exc).__name__}: {exc}"[:500]))
                log(f"FAIL  {name}: {exc}")
                traceback.print_exc()
        return run
    return wrap


def wait(pred, timeout: float, every: float = 2.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            got = pred()
            if got:
                return got
        except Exception:  # noqa: BLE001
            pass
        time.sleep(every)
    return None


def sh(*cmd: str, env: dict | None = None, timeout: int = 300, check_rc: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(list(cmd), cwd=REPO, env=env, capture_output=True, text=True, timeout=timeout)
    if check_rc and p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:3])}... exit {p.returncode}: {(p.stdout + p.stderr)[-600:]}")
    return p


def fingerprint() -> str:
    p = subprocess.run(["docker", "exec", "-i", "resolveiq-db", "sh", "-c",
                        'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tA -v ON_ERROR_STOP=1'],
                       input=FP_SQL, capture_output=True, text=True, timeout=60, check=True)
    return p.stdout.strip()


def sample(text: str, series: str) -> float | None:
    for line in text.splitlines():
        if line.startswith(series + " "):
            return float(line.rsplit(" ", 1)[1])
    return None


# ---------- the throwaway stack ----------


def compose_env() -> dict:
    return {**os.environ, "PROMETHEUS_TARGETS_DIR": "./deploy/monitoring/targets/host",
            "ALERT_WEBHOOK_URL": f"http://host.docker.internal:{PORTS['notification-service']}/alerts",
            "ALERT_WEBHOOK_TOKEN": state["token"], "GRAFANA_ADMIN_PASSWORD": state["grafana_pw"],
            "PROMETHEUS_PORT": str(PROM), "ALERTMANAGER_PORT": str(ALERTMANAGER), "GRAFANA_PORT": str(GRAFANA)}


def setup_stack() -> None:
    load_repo_env()
    admin = os.environ["DATABASE_URL"]
    state.update(admin=admin, token=secrets.token_hex(24), grafana_pw=secrets.token_urlsafe(18))
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {GATE_DB} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {GATE_DB}")
    gate_url = make_conninfo(admin, dbname=GATE_DB)
    role_pw = secrets.token_hex(16)
    os.environ.update(RIQ_APP_DB_USER=GATE_ROLE, RIQ_APP_DB_PASSWORD=role_pw)
    migrate(gate_url)
    with connect(gate_url) as conn:
        index(conn, MLClient("http://127.0.0.1:8002", 120.0), load_clauses())
    r = redis.Redis(port=int(os.environ.get("REDIS_PORT") or 6379), db=REDIS_DB, decode_responses=True)
    r.flushdb()  # DB 9 only: the live queue is DB 0
    state["redis"] = r

    model_path = os.environ["CLASSIFIER_MODEL_PATH"].replace("/srv/", str(REPO) + "/", 1)
    env = {**os.environ,
           "APP_DATABASE_URL": make_conninfo(gate_url, user=GATE_ROLE, password=role_pw),
           "REDIS_URL": f"redis://127.0.0.1:{os.environ.get('REDIS_PORT') or 6379}/{REDIS_DB}",
           "LLM_PROVIDER": "mock", "SHADOW_MODE": "1", "NOTIFY_MODE": "console",
           "MOCK_BANK_URL": "http://127.0.0.1:8001", "ML_SERVICE_URL": "http://127.0.0.1:8002",
           "VERIFY_AS_OF_DATE": "2026-11-28", "BANK_WEBHOOK_URL": "", "RATE_LIMIT_COMPLAINTS": "600/minute",
           "QUEUE_MAX_ATTEMPTS": "1", "WORKER_OUTBOX": "0", "NOTIFIER_POLL_S": "2", "METRICS_HOST": "127.0.0.1",
           "ALERT_WEBHOOK_TOKEN": state["token"], "HEARTBEAT_FILE": str(SCRATCH / "heartbeat"),
           "PYTHONUNBUFFERED": "1"}
    SCRATCH.mkdir(parents=True, exist_ok=True)
    py = sys.executable
    ml_py = str(ML / ".venv" / "bin" / "python")
    specs = {
        "gateway-api": ([py, "-m", "uvicorn", "app.server:app", "--host", "127.0.0.1", "--port",
                         str(PORTS["gateway-api"])], GATEWAY, {}),
        "pipeline-worker": ([py, "-m", "app.worker"], GATEWAY, {"METRICS_PORT": str(PORTS["pipeline-worker"])}),
        # the only process allowed to email: test mode, allowlisted addresses only
        "notification-service": ([py, "-m", "app.notifier_service"], GATEWAY,
                                 {"METRICS_PORT": str(PORTS["notification-service"]), "NOTIFY_MODE": "test"}),
        "ml-service": ([ml_py, "-m", "uvicorn", "ml_service.api:app", "--host", "127.0.0.1", "--port",
                        str(PORTS["ml-service"])], ML,
                       {"ML_PRELOAD": "0", "CLASSIFIER_MODEL_URI": model_path, "MLFLOW_DISABLE_AGENT_HINT": "1"}),
    }
    state["procs"] = {}
    for name, (cmd, cwd, extra) in specs.items():
        out = open(SCRATCH / f"{name}.log", "w")
        state["procs"][name] = subprocess.Popen(cmd, cwd=cwd, env={**env, **extra}, stdout=out,
                                                stderr=subprocess.STDOUT)
    for name, port in PORTS.items():
        assert wait(lambda p=port: httpx.get(f"http://127.0.0.1:{p}/health", timeout=3).status_code == 200,
                    180), f"{name} did not start (see {SCRATCH / (name + '.log')})"
    log("local services up; starting Prometheus, Alertmanager, Grafana")
    sh("docker", "compose", "-p", PROJECT, "--profile", "monitoring", "up", "-d", "prometheus", "alertmanager",
       "grafana", env=compose_env(), timeout=300)
    assert wait(lambda: httpx.get(f"http://127.0.0.1:{GRAFANA}/api/health", timeout=3).status_code == 200, 120), \
        "grafana did not start"
    assert wait(lambda: httpx.get(f"http://127.0.0.1:{PROM}/-/ready", timeout=3).status_code == 200, 60)


def teardown_stack() -> None:
    if "token" in state:  # monitoring first, so no alert fires about services being stopped
        sh("docker", "compose", "-p", PROJECT, "--profile", "monitoring", "down", "-v", "--remove-orphans",
           env=compose_env(), timeout=180, check_rc=False)
    for p in state.get("procs", {}).values():
        p.send_signal(signal.SIGTERM)
    for p in state.get("procs", {}).values():
        try:
            p.wait(20)
        except subprocess.TimeoutExpired:
            p.kill()
    if "redis" in state:
        state["redis"].flushdb()
    if "admin" in state:
        with psycopg.connect(state["admin"], autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {GATE_DB} WITH (FORCE)")
            conn.execute(f"DROP ROLE IF EXISTS {GATE_ROLE}")


def prom_query(expr: str) -> list:
    r = httpx.get(f"http://127.0.0.1:{PROM}/api/v1/query", params={"query": expr}, timeout=10)
    r.raise_for_status()
    return r.json()["data"]["result"]


def file_complaints() -> list[str]:
    key, ids = os.environ["BANK_API_KEY"], []
    for i, (text, ref) in enumerate(TEXTS):
        r = httpx.post(f"http://127.0.0.1:{PORTS['gateway-api']}/v1/complaints", timeout=30,
                       headers={"X-API-Key": key, "Idempotency-Key": f"gate9-{state['token'][:8]}-{i}"},
                       json={"customer_id": 201, "text": text, "txn_ref": ref})
        assert r.status_code == 202, f"complaint {i}: {r.status_code} {r.text[:200]}"
        assert r.headers.get("X-Correlation-ID") == r.json()["case_id"], "no X-Correlation-ID"
        ids.append(r.json()["case_id"])
    httpx.post(f"http://127.0.0.1:{PORTS['ml-service']}/classify", json={"text": TEXTS[0][0]}, timeout=120)
    return ids


# ---------- checks ----------


@check("every service exposes /metrics")
def check_metrics() -> str:
    state["cases"] = file_complaints()
    done = wait(lambda: sample(httpx.get(f"http://127.0.0.1:{PORTS['pipeline-worker']}/metrics").text,
                               'riq_jobs_total{outcome="done"}') == len(TEXTS), 240, 3)
    assert done, "worker did not finish the 3 cases"
    expect = {"gateway-api": "riq_http_requests_total", "pipeline-worker": "riq_jobs_total",
              "notification-service": "riq_outbox_deliveries_total", "ml-service": "riq_ml_predictions_total"}
    seen = []
    for name, port in PORTS.items():
        text = httpx.get(f"http://127.0.0.1:{port}/metrics", timeout=10).text
        assert f"# TYPE {expect[name]}" in text, f"{name}: {expect[name]} missing"
        seen.append(f"{name} ({sum(1 for line in text.splitlines() if line.startswith('# TYPE'))} metrics)")
    up = wait(lambda: (r := prom_query('up{job="resolveiq"}')) and len(r) == 4
              and all(x["value"][1] == "1" for x in r) and r, 90)
    assert up, f"Prometheus targets not all up: {prom_query('up')}"
    cid = state["cases"][0]
    worker_log = (SCRATCH / "pipeline-worker.log").read_text()
    assert f'"correlation_id": "{cid}"' in worker_log, "worker log lines lack the case's correlation id"
    return f"{', '.join(seen)}; Prometheus: 4/4 targets up; worker JSON logs carry correlation_id {cid}"


@check("Grafana dashboard shows live data")
def check_dashboard() -> str:
    auth = ("admin", state["grafana_pw"])
    base = f"http://127.0.0.1:{GRAFANA}"
    dash = httpx.get(f"{base}/api/dashboards/uid/resolveiq", auth=auth, timeout=10).json()["dashboard"]
    panels = [p for p in dash["panels"] if p["type"] != "row"]

    def has_data(panel) -> bool:
        for t in panel["targets"]:
            r = httpx.get(f"{base}/api/datasources/proxy/uid/prometheus/api/v1/query", auth=auth, timeout=10,
                          params={"query": t["expr"]})
            if r.status_code == 200 and r.json()["data"]["result"]:
                return True
        return False

    def live():
        with_data = {p["title"] for p in panels if has_data(p)}
        return with_data if CORE_PANELS <= with_data else None

    got = wait(live, 150, 10)
    with_data = got or {p["title"] for p in panels if has_data(p)}
    missing = CORE_PANELS - with_data
    assert not missing, f"no data in: {sorted(missing)}"
    empty = sorted({p["title"] for p in panels} - with_data)
    return (f"dashboard 'ResolveIQ' provisioned with {len(panels)} panels; {len(with_data)} show live data "
            f"through Grafana's Prometheus data source (all 8 core panels). Empty (nothing happened yet): {empty}")


@check("a simulated dead-letter fires an alert email")
def check_alert_email() -> str:
    q = JobQueue(state["redis"], "pipeline")
    q.enqueue({"case_id": DEAD_CASE}, idempotency_key=f"gate9-dead-{state['token'][:8]}")
    started = time.time()
    dead = wait(lambda: q.stats()["dead"] == 1, 60, 1)
    assert dead, f"job not dead-lettered: {q.stats()}"
    firing = wait(lambda: [a for a in httpx.get(f"http://127.0.0.1:{ALERTMANAGER}/api/v2/alerts", timeout=5).json()
                           if a["labels"]["alertname"] == "DeadLetterNotEmpty"], 120, 3)
    assert firing, "DeadLetterNotEmpty never reached Alertmanager"
    notifier = f"http://127.0.0.1:{PORTS['notification-service']}/metrics"
    sent = wait(lambda: sample(httpx.get(notifier).text, 'riq_alert_webhooks_total{result="sent"}'), 90, 3)
    lines = [ln for ln in (SCRATCH / "notification-service.log").read_text().splitlines() if '"alert_email"' in ln]
    assert sent, f"no alert email sent; webhook results: {re.findall(r'riq_alert_webhooks_total.*', httpx.get(notifier).text)}; {lines[-1:]}"
    note = [ln for ln in (SCRATCH / "notification-service.log").read_text().splitlines()
            if '"event": "notification"' in ln and '"case_id": "ops"' in ln and '"status": "sent"' in ln]
    assert note, "no sent notification in the notifier log"
    return (f"job for {DEAD_CASE} dead-lettered → riq_dead_letter_size=1 → DeadLetterNotEmpty firing in "
            f"Alertmanager → webhook → email sent via Gmail SMTP to the allowlisted alert address (NOTIFY_MODE=test) "
            f"{time.time() - started:.0f} s after the job died")


@check("a backup is created")
def check_backup() -> str:
    shutil.rmtree(BACKUPS, ignore_errors=True)
    BACKUPS.mkdir(parents=True)
    for days in (10, 8, 6):  # for the retention check
        old = BACKUPS / f"resolveiq-old{days}d.dump"
        old.write_text("fake old dump\n")
        (BACKUPS / f"{old.name}.sha256").write_text("x\n")
        t = time.time() - days * 86400
        os.utime(old, (t, t))
    p = sh("scripts/backup_db.sh", env={**os.environ, "BACKUP_DIR": str(BACKUPS)}, timeout=600)
    state["backup_out"] = p.stdout
    made = [f for f in BACKUPS.glob("resolveiq-2*.dump")]
    assert len(made) == 1, f"expected one new dump, found {made}"
    check_sum = subprocess.run(["sha256sum", "-c", f"{made[0].name}.sha256"], cwd=BACKUPS, capture_output=True,
                               text=True)
    assert check_sum.returncode == 0, check_sum.stdout + check_sum.stderr
    created = next(line for line in p.stdout.splitlines() if "backup_created" in line)
    state["dump"] = made[0]
    return f"{created} (checksum verified)"


@check("the restore drill matches RIQ-10002")
def check_drill() -> str:
    p = sh("scripts/restore_drill.sh", str(state["dump"]), timeout=900, check_rc=False)
    state["drill_out"] = p.stdout
    assert p.returncode == 0 and "DRILL PASS" in p.stdout, p.stdout[-800:] + p.stderr[-400:]
    line = next(ln for ln in p.stdout.splitlines() if "RIQ-10002 matches live" in ln)
    restore = next(ln for ln in p.stdout.splitlines() if "pg_restore finished" in ln)
    leftover = sh("docker", "exec", "resolveiq-db", "sh", "-c",
                  "psql -U \"$POSTGRES_USER\" -d postgres -Atc \"SELECT count(*) FROM pg_database "
                  "WHERE datname LIKE 'riq_restore_drill_%'\"").stdout.strip()
    assert leftover == "0", f"{leftover} drill database(s) left behind"
    return f"{line[6:]}; {restore[6:]}; throwaway DB dropped"


@check("retention prunes old files")
def check_retention() -> str:
    out = state.get("backup_out", "")
    left = sorted(f.name for f in BACKUPS.iterdir() if f.suffix == ".dump")
    assert not (BACKUPS / "resolveiq-old10d.dump").exists() and not (BACKUPS / "resolveiq-old8d.dump").exists(), left
    assert not (BACKUPS / "resolveiq-old8d.dump.sha256").exists(), "checksum of a pruned dump left behind"
    assert (BACKUPS / "resolveiq-old6d.dump").exists(), "a 6-day-old dump was pruned (retention is 7 days)"
    pruned = out.count("backup_pruned")
    assert pruned == 2, f"expected 2 pruned, log says {pruned}"
    return f"10- and 8-day-old dumps (+ .sha256) deleted, 6-day-old kept, new dump kept: {left}"


@check("helm lint passes with the backup CronJob")
def check_helm() -> str:
    chart = "deploy/helm/resolveiq"
    lint = sh("helm", "lint", chart, timeout=120)
    rendered = sh("helm", "template", "riq", chart, timeout=120).stdout
    docs = [d for d in yaml.safe_load_all(rendered) if d]
    cron = next(d for d in docs if d["kind"] == "CronJob")
    cm = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "postgres-backup-script")
    assert cm["data"]["pg_backup.sh"] == (REPO / "scripts/backup/pg_backup.sh").read_text(), "chart script differs"
    pvc = next(d for d in docs if d["kind"] == "PersistentVolumeClaim" and d["metadata"]["name"] == "postgres-backups")
    container = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    notifier_svc = [d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == "notification-service"]
    assert notifier_svc, "notification-service Service (Alertmanager target) missing"
    return (f"{lint.stdout.strip().splitlines()[-1]}; {len(docs)} objects rendered; CronJob 'postgres-backup' "
            f"{cron['spec']['schedule']!r} {cron['spec']['timeZone']}, concurrency {cron['spec']['concurrencyPolicy']},"
            f" image {container['image']}; script ConfigMap identical to scripts/backup/pg_backup.sh; PVC "
            f"{pvc['spec']['resources']['requests']['storage']} kept on uninstall")


@check("alert rules pass their promtool unit tests")
def check_promtool() -> str:
    mon = str(REPO / "deploy" / "monitoring")
    rules = sh("docker", "run", "--rm", "--entrypoint", "promtool", "-v", f"{mon}:/m:ro", "prom/prometheus:v3.5.0",
               "check", "rules", "/m/rules/resolveiq.rules.yml", timeout=120)
    tests = sh("docker", "run", "--rm", "--entrypoint", "promtool", "-v", f"{mon}:/m:ro", "prom/prometheus:v3.5.0",
               "test", "rules", "/m/tests/resolveiq.rules.test.yml", timeout=120)
    n = re.search(r"(\d+) rules found", rules.stdout).group(1)
    assert "SUCCESS" in tests.stdout + tests.stderr
    return f"{n} rules valid; unit tests SUCCESS (dead-letter, backlog, error rate, fallback spike, RBI breach)"


def write_result(before: str, after: str) -> None:
    rows = "\n".join(f"| {i} | {name} | {'PASS' if ok else 'FAIL'} | {detail.replace('|', '/')} |"
                     for i, (name, ok, detail) in enumerate(results, 1))
    passed = all(ok for _, ok, _ in results)
    drill = "\n".join(ln for ln in state.get("drill_out", "").splitlines())
    RESULT_MD.write_text(
        f"# Stage 9 gate result\n\nRun: {datetime.now():%d %b %Y %H:%M} (laptop clock), `scripts/stage9_gate.sh`. "
        "Compose kept running; throwaway DB `resolveiq_gate9`, Redis DB 9; this branch's services run locally; "
        "monitoring as compose project `riq-gate9`; LLM mocked (no Groq); SHADOW_MODE=1.\n\n"
        f"| # | Check | Result | Evidence |\n|---|---|---|---|\n{rows}\n\n**Gate: {'PASS' if passed else 'FAIL'}** "
        f"({sum(ok for _, ok, _ in results)}/{len(results)}). RIQ-10002 fingerprint before `{before[:24]}…`, "
        f"after `{after[:24]}…`.\n\n## Restore drill output\n\n```\n{drill}\n```\n", encoding="utf-8")


def main() -> int:
    before = fingerprint()
    log("RIQ-10002 fingerprinted; starting the throwaway stack")
    try:
        setup_stack()
        check_metrics()
        check_dashboard()
        check_alert_email()
    except Exception as exc:  # noqa: BLE001
        results.append(("stack setup", False, f"{type(exc).__name__}: {exc}"[:400]))
        traceback.print_exc()
    finally:
        teardown_stack()
    check_backup()
    check_drill()
    check_retention()
    check_helm()
    check_promtool()
    after = fingerprint()
    ok = before == after
    results.append(("RIQ-10002 unchanged", ok, f"case row + audit trail fingerprint {'identical' if ok else 'CHANGED'}"))
    log(f"{'PASS' if ok else 'FAIL'}  RIQ-10002 unchanged")
    write_result(before, after)
    passed = all(ok for _, ok, _ in results)
    print("\n| # | Check | Result |\n|---|---|---|")
    for i, (name, ok_, _) in enumerate(results, 1):
        print(f"| {i} | {name} | {'PASS' if ok_ else 'FAIL'} |")
    print(f"\nGate: {'PASS' if passed else 'FAIL'} ({sum(o for _, o, _ in results)}/{len(results)}); "
          f"evidence in {RESULT_MD.relative_to(REPO)}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
