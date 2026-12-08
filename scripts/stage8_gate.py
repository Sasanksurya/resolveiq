"""Stage 8 gate: SDK, prompt versions, eval trigger, MLflow tracking + alert, governance, promotion gate,
Prefect recall@5 flow, multilingual checks, Hugging Face dry run, RIQ-10002.

    scripts/stage8_gate.sh

Runs next to the compose stack (which keeps running for the Groq script): a throwaway database
`resolveiq_gate8` on the compose Postgres (dropped afterwards), this branch's gateway and
notification-service started locally with uvicorn on 127.0.0.1:8018, the compose mock-bank and
ml-service. LLM_PROVIDER=mock (no Groq), NOTIFY_MODE=console and SHADOW_MODE=1 (nothing sent).
MLflow writes to a scratch SQLite file under services/ml-service/artifacts/gate8 (gitignored).
"""

from __future__ import annotations

import json
import os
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
sys.path[:0] = [str(GATEWAY), str(REPO / "sdk" / "python"), str(REPO / "scripts")]

import httpx  # noqa: E402
import psycopg  # noqa: E402
from app.auth import hash_password  # noqa: E402
from app.config import load_repo_env  # noqa: E402
from app.migrate import migrate  # noqa: E402
from app.webhook import sign  # noqa: E402
from psycopg.conninfo import make_conninfo  # noqa: E402
from resolveiq import ResolveIQ  # noqa: E402
from riq_pipeline import prompts  # noqa: E402
from riq_pipeline.index_rbi import connect, index  # noqa: E402
from riq_pipeline.ml_client import MLClient  # noqa: E402
from riq_pipeline.rbi_clauses import load_clauses  # noqa: E402

GATE_DB, GATE_ROLE = "resolveiq_gate8", "riq_gate8_app"
PORT = 8018
BASE = f"http://127.0.0.1:{PORT}"
SCRATCH = ML / "artifacts" / "gate8"
RESULT_MD = REPO / "docs" / "stages" / "stage-8-gate.md"
UPI_REF = "UPI684866618892"
UPI_TEXT = ("My name is Sasank Test. On 20 Nov 2026 I paid Rs 12,000 by UPI to freshmart.store@okaxis "
            f"(ref {UPI_REF}). The amount was debited but the merchant says it was never received.")
FP_SQL = ("SELECT (SELECT md5(c::text) FROM riq.cases c WHERE case_id = 'RIQ-10002') || ':' || "
          "(SELECT count(*) || ':' || md5(string_agg(a::text, '|' ORDER BY id)) FROM riq.audit_log a "
          "WHERE case_id = 'RIQ-10002');")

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
                results.append((name, False, f"{type(exc).__name__}: {exc}"[:400]))
                log(f"FAIL  {name}: {exc}")
                traceback.print_exc()
        return run
    return wrap


def wait(pred, timeout: float, every: float = 1.0):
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


def fingerprint() -> str:
    p = subprocess.run(["docker", "exec", "-i", "resolveiq-db", "sh", "-c",
                        'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tA -v ON_ERROR_STOP=1'],
                       input=FP_SQL, capture_output=True, text=True, timeout=60, check=True)
    return p.stdout.strip()


# ---------- the throwaway stack ----------


def setup_stack() -> None:
    load_repo_env()
    admin = os.environ["DATABASE_URL"]
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {GATE_DB} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {GATE_DB}")
    gate_url = make_conninfo(admin, dbname=GATE_DB)
    role_pw = secrets.token_hex(16)
    os.environ.update(RIQ_APP_DB_USER=GATE_ROLE, RIQ_APP_DB_PASSWORD=role_pw)
    migrate(gate_url)
    with connect(gate_url) as conn:
        index(conn, MLClient("http://127.0.0.1:8002", 120.0), load_clauses())
    password, checker_password = secrets.token_urlsafe(18), secrets.token_urlsafe(18)
    state.update(password=password, checker_password=checker_password, admin=admin)
    env = {**os.environ,
           "APP_DATABASE_URL": make_conninfo(gate_url, user=GATE_ROLE, password=role_pw),
           "REDIS_URL": "",                       # no queue: the gateway runs cases in-process
           "LLM_PROVIDER": "mock", "NOTIFY_MODE": "console", "SHADOW_MODE": "1",
           "MOCK_BANK_URL": "http://127.0.0.1:8001", "ML_SERVICE_URL": "http://127.0.0.1:8002",
           "VERIFY_AS_OF_DATE": "2026-11-28", "ANALYST_USERNAME": "gate8",
           "ANALYST_PASSWORD_HASH": hash_password(password), "MANAGER_USERNAME": "gate8-checker",
           "MANAGER_PASSWORD_HASH": hash_password(checker_password),
           "BANK_WEBHOOK_URL": "", "RATE_LIMIT_COMPLAINTS": "600/minute", "NOTIFIER_POLL_S": "1"}
    SCRATCH.mkdir(parents=True, exist_ok=True)
    gw_log, nt_log = open(SCRATCH / "gateway.log", "w"), open(SCRATCH / "notifier.log", "w")
    state["procs"] = [
        subprocess.Popen([sys.executable, "-m", "uvicorn", "app.server:app", "--host", "127.0.0.1", "--port",
                          str(PORT)], cwd=GATEWAY, env=env, stdout=gw_log, stderr=subprocess.STDOUT),
        subprocess.Popen([sys.executable, "-m", "app.notifier_service"], cwd=GATEWAY, env=env,
                         stdout=nt_log, stderr=subprocess.STDOUT)]
    assert wait(lambda: httpx.get(f"{BASE}/health", timeout=2).status_code == 200, 90), "gateway did not start"


def teardown_stack() -> None:
    for p in state.get("procs", []):
        p.send_signal(signal.SIGTERM)
    for p in state.get("procs", []):
        try:
            p.wait(15)
        except subprocess.TimeoutExpired:
            p.kill()
    if "admin" in state:
        with psycopg.connect(state["admin"], autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {GATE_DB} WITH (FORCE)")
            conn.execute(f"DROP ROLE IF EXISTS {GATE_ROLE}")


def analyst() -> dict:
    r = httpx.post(f"{BASE}/v1/auth/login", json={"username": "gate8", "password": state["password"]})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def checker() -> dict:
    r = httpx.post(f"{BASE}/v1/auth/login",
                   json={"username": "gate8-checker", "password": state["checker_password"]})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def case(case_id: str) -> dict:
    r = httpx.get(f"{BASE}/v1/cases/{case_id}", headers=state["auth"], timeout=10)
    r.raise_for_status()
    return r.json()


# ---------- checks ----------


@check("SDK works against the running gateway")
def check_sdk() -> str:
    state["auth"] = analyst()
    key = os.environ["BANK_API_KEY"]
    with ResolveIQ(BASE, api_key=key) as riq:
        accepted = riq.complaints.create(201, UPI_TEXT, txn_ref=UPI_REF)
        again = riq.complaints.create(201, UPI_TEXT, txn_ref=UPI_REF, idempotency_key=accepted.idempotency_key)
        assert again.case_id == accepted.case_id and again.duplicate_request, "idempotent retry made a new case"
        state["case_id"] = accepted.case_id
        done = wait(lambda: case(accepted.case_id)["status"] in {"awaiting_approval", "needs_human"}, 120)
        assert done and case(accepted.case_id)["status"] == "awaiting_approval", \
            f"case ended {case(accepted.case_id)['status']}"
        mid = riq.complaints.status(accepted.case_id)
        r = httpx.post(f"{BASE}/v1/cases/{accepted.case_id}/approve", headers=state["auth"])
        assert r.status_code == 200 and r.json()["status"] == "pending_checker", f"approve {r.status_code} {r.text}"
        r = httpx.post(f"{BASE}/v1/cases/{accepted.case_id}/check", headers=checker(),  # over Rs 10,000
                       json={"decision": "approve"})
        assert r.status_code == 200 and r.json()["status"] == "approved", f"check {r.status_code} {r.text}"
        final = wait(lambda: (s := riq.complaints.status(accepted.case_id)).status == "Resolved"
                     and len(s.messages) == 3 and s, 60)
        assert final, "status never reached Resolved with 3 messages"
        mine = riq.customers.complaints(201)
        assert accepted.case_id in [c.case_id for c in mine]
        body = json.dumps({"event": "complaint.resolved", "case_id": accepted.case_id}).encode()
        event = riq.webhooks.verify(body, sign("gate-secret", body), "gate-secret")
        assert event["case_id"] == accepted.case_id
    return (f"create → {accepted.case_id} (idempotent retry → same case); status {mid.status!r} → maker → checker approved → "
            f"{final.status!r} with messages {[m.status for m in final.messages]}; customers.complaints(201) lists "
            "it; webhooks.verify accepts the gateway's signature")


@check("prompt version recorded on a case")
def check_prompt_on_case() -> str:
    c = case(state["case_id"])
    draft = c["draft"]
    assert draft["prompt"] == f"draft_reply@v{prompts.load('draft_reply').version}", draft.get("prompt")
    assert draft["model"] == "mock-llm" and draft["usage"]["in"] > 0
    drafted = [a for a in c["audit"] if a["action"] == "drafted"]
    assert drafted and drafted[0]["after"]["draft"]["prompt"] == draft["prompt"], "not in the audit trail"
    log_lines = [json.loads(line[line.index("{"):]) for line in (SCRATCH / "gateway.log").read_text().splitlines()
                 if '"llm_call"' in line]
    tagged = [x for x in log_lines if x.get("prompt_id") == "draft_reply"]
    assert tagged and tagged[-1]["prompt_version"] and tagged[-1]["tokens_in"], "llm_call log has no prompt/tokens"
    return (f"{state['case_id']}: draft.prompt = {draft['prompt']}, model {draft['model']}, tokens in/out "
            f"{draft['usage']['in']}/{draft['usage']['out']} (estimated); also in the audit row 'drafted' and the "
            f"llm_call log line")


@check("a deliberate prompt change triggers the eval job")
def check_prompt_change() -> str:
    from prompt_change_triggers import triggered

    wt = SCRATCH / "prompt-change-wt"
    shutil.rmtree(wt, ignore_errors=True)
    subprocess.run(["git", "worktree", "prune"], cwd=REPO, check=True)
    subprocess.run(["git", "worktree", "add", "--detach", str(wt), "HEAD"], cwd=REPO, check=True, capture_output=True)
    try:
        f = wt / "config" / "prompts" / "draft_reply.md"
        f.write_text(f.read_text().replace("Plain, polite English.", "Plain, warm English."))
        unbumped = prompts.lock_problems(wt / "config" / "prompts")
        assert unbumped and "bump" in unbumped[0], "an unversioned prompt change was not caught"
        f.write_text(f.read_text().replace("version: 1", "version: 2"))
        prompts.write_lock(wt / "config" / "prompts")
        assert prompts.lock_problems(wt / "config" / "prompts") == []
        git = ["git", "-c", "user.name=gate", "-c", "user.email=gate@localhost"]
        subprocess.run([*git, "commit", "-qam", "gate: prompt change"], cwd=wt, check=True)
        files = subprocess.run(["git", "diff", "--name-only", "HEAD~1...HEAD"], cwd=wt, capture_output=True,
                               text=True, check=True).stdout.split()
        runs = triggered(files, wt / ".github" / "workflows")
        assert runs.get("llm-eval.yml"), f"llm-eval not triggered by {files}"
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=REPO, check=False)
    return (f"in a scratch worktree: text changed without a version bump → lock test fails ({unbumped[0][:60]}…); "
            f"bumped to v2 + locked → passes; the commit touches {files} → "
            + ", ".join(f"{k} {'RUNS' if v else 'skipped'}" for k, v in runs.items()))


def quality(*args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "MLFLOW_TRACKING_URI": f"sqlite:///{SCRATCH / 'mlflow.db'}",
           "QUALITY_ALERT_DIR": str(SCRATCH / "alerts")}
    return subprocess.run(["uv", "run", "--quiet", "python", "-m", "ml_service.quality", *args], cwd=ML, env=env,
                          capture_output=True, text=True, timeout=600)


@check("an MLflow run shows the quality metrics")
def check_mlflow() -> str:
    for f in ("mlflow.db",):
        (SCRATCH / f).unlink(missing_ok=True)
    shutil.rmtree(SCRATCH / "alerts", ignore_errors=True)
    sc = subprocess.run(["uv", "run", "--quiet", "python", "-m", "riq_eval.scorecard", "--mock-llm", "--limit", "40"],
                        cwd=REPO / "eval", capture_output=True, text=True, timeout=900)
    assert sc.returncode == 0, f"scorecard exit {sc.returncode}: {sc.stdout[-300:]}{sc.stderr[-300:]}"
    report = REPO / "eval" / "reports" / "scorecard.json"
    state["report"] = report
    first = quality("log", str(report))
    assert first.returncode == 0, first.stdout + first.stderr
    second = quality("log", str(report))
    assert second.returncode == 0, second.stdout + second.stderr
    hist = [json.loads(line) for line in quality("history", "--source", "scorecard").stdout.splitlines()]
    assert len(hist) == 2 and "category_accuracy" in hist[0], hist
    keys = sorted(k for k in hist[0] if k not in {"run_id", "source", "llm", "regression"})
    return (f"2 runs in experiment riq-quality ({len(keys)} metrics each, e.g. category_accuracy "
            f"{hist[0]['category_accuracy']:.3f}, mistakes_caught {hist[0].get('mistakes_caught', float('nan')):.3f}); "
            "params: source, llm=mock, prompt versions, git commit")


@check("a simulated metric drop raises an alert")
def check_alert() -> str:
    report = json.loads(state["report"].read_text())
    metric = "category_accuracy"
    report["metrics"][metric] = round(report["metrics"][metric] - 0.15, 4)
    dropped = SCRATCH / "scorecard-dropped.json"
    dropped.write_text(json.dumps(report))
    r = quality("log", str(dropped))
    alerts = list((SCRATCH / "alerts").glob("quality-alert-*.md"))
    hist = [json.loads(line) for line in quality("history", "--source", "scorecard").stdout.splitlines()]
    assert r.returncode == 3, f"exit {r.returncode}: {r.stdout[-300:]}"
    assert alerts and metric in alerts[0].read_text() and hist[0]["regression"] == "true"
    return (f"{metric} lowered by 0.15 → exit 3, 'QUALITY ALERT' printed, run tagged regression=true, "
            f"alert file {alerts[0].name}")


SCRATCH_ENV = {"MLFLOW_DISABLE_AGENT_HINT": "1", "PREFECT_SERVER_ANALYTICS_ENABLED": "false"}


@check("classifier promotion gate (macro-F1 up, no category drops > threshold)")
def check_promotion() -> str:
    db = SCRATCH / "promotion.db"
    db.unlink(missing_ok=True)
    env = {**os.environ, **SCRATCH_ENV, "MLFLOW_TRACKING_URI": f"sqlite:///{db}", "PYTHONPATH": str(ML)}
    r = subprocess.run(["uv", "run", "--quiet", "python", str(REPO / "scripts" / "gate8_promotion_demo.py")],
                       cwd=ML, env=env, capture_output=True, text=True, timeout=600)
    line = next((x for x in r.stdout.splitlines() if x.startswith("GATE_JSON ")), None)
    assert r.returncode == 0 and line, r.stdout[-400:] + r.stderr[-400:]
    out = json.loads(line.removeprefix("GATE_JSON "))
    v = out["versions"]
    assert out["codes"] == [0, 0, 4] and out["champion"] == "2", out
    assert [x["promotion"] for x in v] == ["promoted", "promoted", "rejected"] and "drop" in v[2]["reasons"], v
    return (f"scratch registry, real CLI `ml_service.promotion check`: v1 promoted (no champion); v2 promoted "
            f"({v[1]['reasons']}); v3 REJECTED (exit 4) although macro-F1 rose: {v[2]['reasons']}; "
            f"alias champion stays on v{out['champion']}; verdicts tagged on each version")


def retrieval_flow(json_out: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, **SCRATCH_ENV, "MLFLOW_TRACKING_URI": f"sqlite:///{SCRATCH / 'retrieval.db'}",
           "PREFECT_HOME": str(SCRATCH / "prefect")}
    return subprocess.run(["uv", "run", "--quiet", "python", "rbi_retrieval_flow.py", "--ml-url",
                           "http://127.0.0.1:8002", "--json", str(json_out)], cwd=REPO / "pipelines", env=env,
                          capture_output=True, text=True, timeout=900)


@check("Prefect retrieval flow tracks recall@5 in MLflow")
def check_retrieval_flow() -> str:
    (SCRATCH / "retrieval.db").unlink(missing_ok=True)
    shutil.rmtree(SCRATCH / "prefect", ignore_errors=True)
    runs = []
    for i in (1, 2):
        out = SCRATCH / f"retrieval-{i}.json"
        r = retrieval_flow(out)
        assert r.returncode == 0, f"flow exit {r.returncode}: {(r.stdout + r.stderr)[-500:]}"
        assert "Finished in state Completed()" in r.stdout + r.stderr, "Prefect flow did not complete"
        runs.append(json.loads(out.read_text()))
    first, second = runs
    m = second["metrics"]
    assert second["mode"] == "vectors+rerank", second["mode"]
    assert second["previous"] == first["recall_at_5"] and not second["regression"]
    assert {"recall_at_5.en", "recall_at_5.hi-en", "recall_at_5.te-en"} <= set(m), m
    return (f"flow rbi-retrieval (local Prefect, 6 tasks) ran twice with ml-service embeddings + reranker: "
            f"recall@5 {m['recall_at_5']:.3f}, MRR {m['mrr']:.3f} on {m['cases']} golden cases "
            f"(en {m['recall_at_5.en']:.2f}, hi-en {m['recall_at_5.hi-en']:.2f}, te-en {m['recall_at_5.te-en']:.2f}); "
            f"runs in MLflow experiment riq-retrieval, the 2nd compared with the 1st (regression=false)")


@check("multilingual: Hinglish + Telugu-English through classify and fact extraction")
def check_multilingual() -> str:
    r = subprocess.run(["uv", "run", "--quiet", "pytest", "-q", "-p", "no:warnings", "tests/test_multilingual.py"],
                       cwd=REPO / "services" / "pipeline-worker", capture_output=True, text=True, timeout=600)
    summary = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr[-300:]
    assert r.returncode == 0, summary
    from riq_pipeline.signals import india_hint

    rows = [json.loads(x) for x in (REPO / "eval" / "golden" / "golden.jsonl").read_text().splitlines()]
    per = {}
    for row in rows:
        e = row["expected"]
        if row["language"] in {"hi-en", "te-en"} and e["mistake_type"]:
            h = india_hint(row["text"])
            ok = h.category == e["rbi_category"] and h.claimed_issue and h.claimed_issue.name == e["mistake_type"]
            per.setdefault(row["language"], []).append(bool(ok))
    assert all(all(v) for v in per.values()), per
    return (f"tests/test_multilingual.py: {summary} (golden hi-en + te-en cases, ML down and ML disagreeing, "
            "mock LLM; amounts, dates, refs, PII redaction; hand-written + Telugu-script cases); keyword category + "
            "mistake: " + ", ".join(f"{k} {sum(v)}/{len(v)}" for k, v in sorted(per.items())))


@check("Hugging Face upload script ready (dry run)")
def check_hf() -> str:
    out = SCRATCH / "hf-staging"
    r = subprocess.run(["bash", str(REPO / "scripts" / "publish_hf.sh"), "your-hf-username", "--dry-run", "--out",
                        str(out)], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    need = ["dataset/golden.jsonl", "dataset/README.md", "model/README.md", "model/classifier_model.sha256"]
    assert all((out / f).exists() for f in need), [f for f in need if not (out / f).exists()]
    has_model = (out / "model" / "model" / "MLmodel").exists()
    cards = [(out / f).read_text().startswith("---\n") for f in ("model/README.md", "dataset/README.md")]
    assert all(cards) and "HF_TOKEN=" in (REPO / ".env.example").read_text()
    n = sum(1 for f in out.rglob("*") if f.is_file())
    return (f"scripts/publish_hf.sh --dry-run staged {n} files: model card + {'MLflow model' if has_model else 'NO model (run fetch_model.sh)'}"
            " + SHA-256 pin, dataset card + golden.jsonl; HF_TOKEN in .env.example. Not uploaded (no HF account yet)")


@check("governance docs exist and match the code")
def check_governance() -> str:
    import check_governance

    rows = check_governance.checks()
    bad = [n for n, ok, _ in rows if not ok]
    assert not bad, bad
    return f"{len(rows)} code-vs-doc checks pass (prompt versions, PII entities, audit actions, roles, flags, model version)"


def write_result(before: str, after: str) -> None:
    passed = all(ok for _, ok, _ in results)
    rows = "\n".join(f"| {i} | {n} | {'PASS' if ok else 'FAIL'} | {d} |" for i, (n, ok, d) in enumerate(results, 1))
    RESULT_MD.write_text(
        f"# Stage 8 gate result\n\nRun: {datetime.now():%d %b %Y %H:%M} (laptop clock, UTC), `scripts/stage8_gate.sh`. "
        "Compose kept running; throwaway DB `resolveiq_gate8`; LLM mocked (no Groq); SHADOW_MODE=1.\n\n"
        f"| # | Check | Result | Evidence |\n|---|---|---|---|\n{rows}\n\n**Gate: {'PASS' if passed else 'FAIL'}** "
        f"({sum(ok for _, ok, _ in results)}/{len(results)}). RIQ-10002 fingerprint before `{before[:24]}…`, "
        f"after `{after[:24]}…`.\n", encoding="utf-8")


def main() -> int:
    before = fingerprint()
    log("RIQ-10002 fingerprinted; starting the throwaway stack")
    try:
        setup_stack()
        check_sdk()
        check_prompt_on_case()
    except Exception as exc:  # noqa: BLE001
        results.append(("stack setup", False, f"{type(exc).__name__}: {exc}"[:300]))
        traceback.print_exc()
    finally:
        teardown_stack()
    check_prompt_change()
    check_mlflow()
    check_alert()
    check_governance()
    check_promotion()
    check_retrieval_flow()
    check_multilingual()
    check_hf()
    after = fingerprint()
    results.append(("RIQ-10002 unchanged", before == after and bool(before), "md5 of the case row + audit rows identical"))
    log(f"{'PASS' if results[-1][1] else 'FAIL'}  RIQ-10002 unchanged")
    write_result(before, after)
    print("\n| # | Check | Result |\n|---|---|---|")
    for i, (n, ok, _) in enumerate(results, 1):
        print(f"| {i} | {n} | {'PASS' if ok else 'FAIL'} |")
    passed = all(ok for _, ok, _ in results)
    print(f"STAGE 8 GATE: {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
