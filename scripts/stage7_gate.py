"""Stage 7 gate: the whole stack on kind, from an empty namespace to a clean uninstall.

    scripts/stage7_gate.sh        # wraps this file; needs kind, kubectl, helm, docker

Light on RAM: the compose stack is stopped while the cluster runs and started again at the
end (stop/start only, never `down`, volumes untouched). The kind node is stopped afterwards.
No Groq calls (LLM_PROVIDER=mock), NOTIFY_MODE=console (nothing leaves the cluster).
Throwaway analyst and checker passwords are generated for the cluster; your .env logins are not used.

Checks:
  1 helm install works from scratch      5 HPA scales the worker under load
  2 all pods healthy                     6 helm uninstall cleans up (backup PVC kept)
  3 one complaint end to end via ingress 7 RIQ-10002 unchanged (real DB, read only)
  4 kill a pod -> it self-heals and the case resumes
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MAIN = Path(os.environ.get("MAIN_CHECKOUT", Path.home() / "projects" / "resolveiq"))
NS, REL, CTX = "resolveiq", "riq", "kind-resolveiq"
BACKUP_PVC = "postgres-backups"
BASE = "http://127.0.0.1:8081"   # the ingress; Python/glibc doesn't resolve *.localhost,
HOST = "riq.localhost"            # so the ingress host goes in the Host header
RESULT_MD = REPO / "docs" / "stages" / "stage-7-gate.md"
UPI_REF = "UPI684866618892"
UPI_TEXT = ("My name is Sasank Test. On 20 Nov 2026 I paid Rs 12,000 by UPI to freshmart.store@okaxis "
            f"(ref {UPI_REF}). The amount was debited but the merchant says it was never received.")
FP_SQL = ("SELECT (SELECT md5(c::text) FROM riq.cases c WHERE case_id = 'RIQ-10002') || ':' || "
          "(SELECT count(*) || ':' || md5(string_agg(a::text, '|' ORDER BY id)) FROM riq.audit_log a "
          "WHERE case_id = 'RIQ-10002')")
CHECKER = "gate-checker"
TERMINAL = {"awaiting_approval", "needs_human", "approved", "edited_and_approved", "escalated"}
STATUS_ACTIONS = {"awaiting_approval", "needs_human"}

results: list[tuple[str, bool, str]] = []
os.environ["PATH"] = f"{Path.home() / '.local' / 'bin'}:{os.environ['PATH']}"


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def sh(cmd: str, check: bool = True, timeout: int = 900, cwd: Path = REPO) -> str:
    p = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError(f"{cmd!r} failed ({p.returncode}): {(p.stderr or p.stdout)[-800:]}")
    return p.stdout.strip()


def kc(args: str, check: bool = True, timeout: int = 300) -> str:
    return sh(f"kubectl --context {CTX} -n {NS} {args}", check, timeout)


def record(name: str, ok: bool, detail: str) -> None:
    results.append((name, ok, detail))
    log(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")


def wait(pred, timeout: float, every: float = 3.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            got = pred()
            if got:
                return got
        except Exception:  # noqa: BLE001 - keep polling through transient errors
            pass
        time.sleep(every)
    return None


def http(method: str, path: str, body: dict | None = None, headers: dict | None = None):
    req = urllib.request.Request(BASE + path, method=method, headers={"Content-Type": "application/json",
                                 "Host": HOST, **(headers or {})}, data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:300]


def file_complaint(text: str = UPI_TEXT, ref: str | None = UPI_REF) -> str:
    status, body = http("POST", "/intake/complaints", {"customer_id": 201, "text": text, "txn_ref": ref},
                        {"Idempotency-Key": f"gate7-{secrets.token_hex(8)}"})
    assert status == 202, f"intake returned {status}: {body}"
    return body["case_id"]


def fingerprint() -> str:
    p = subprocess.run(["docker", "exec", "-i", "resolveiq-db", "sh", "-c",
                        'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tA -v ON_ERROR_STOP=1'],
                       input=FP_SQL + ";", capture_output=True, text=True, timeout=60, check=True)
    return p.stdout.strip()


def compose(cmd: str) -> None:
    sh(f"docker compose {cmd}", cwd=MAIN, timeout=300)


# ---------- phases ----------


def phase_cluster_up(password_hash: str, checker_hash: str) -> None:
    log("stopping compose (stop only) and starting the kind node")
    compose("stop")
    if "resolveiq" not in sh("kind get clusters", check=False).split():
        sh("scripts/k8s_up.sh", timeout=900)
    else:
        sh("docker start resolveiq-control-plane")
    # Right after `docker start` the API server answers before its RBAC is loaded: retry.
    assert wait(lambda: sh(f"kubectl --context {CTX} wait --for=condition=Ready node --all --timeout=20s",
                           timeout=30) or "ready", 300, every=5), "kind node not Ready"
    assert wait(lambda: "Running" in kc("get pods -n kube-system -l k8s-app=kube-dns --no-headers", check=False)
                or None, 180, every=5), "coredns not running"
    for img in ("riq-gateway", "riq-ml", "riq-mock-bank", "riq-frontend"):
        sh(f"kind load docker-image {img}:stage7 --name resolveiq", timeout=900)
    # From scratch: no release, no namespace, no volumes left from earlier runs.
    sh(f"helm --kube-context {CTX} uninstall {REL} -n {NS} --wait", check=False, timeout=300)
    sh(f"kubectl --context {CTX} delete namespace {NS} --wait --timeout=180s", check=False, timeout=200)
    sh(f"ANALYST_PASSWORD_HASH='{password_hash}' MANAGER_USERNAME={CHECKER} "
       f"MANAGER_PASSWORD_HASH='{checker_hash}' scripts/k8s_secret.sh", timeout=120)


def check_install() -> None:
    t = time.time()
    try:
        sh(f"helm --kube-context {CTX} install {REL} deploy/helm/resolveiq -n {NS} --wait --wait-for-jobs "
           "--timeout 25m", timeout=1560)  # generous for an 8 GB laptop
        record("helm install works from scratch", True, f"empty namespace → deployed in {time.time() - t:.0f} s "
               "(bootstrap Job: seed, migrate, index RBI)")
    except Exception as exc:  # noqa: BLE001
        record("helm install works from scratch", False, str(exc)[-300:])


def check_pods() -> None:
    pods = json.loads(kc("get pods -o json"))["items"]
    bad, restarts = [], 0
    for p in pods:
        phase = p["status"]["phase"]
        statuses = p["status"].get("containerStatuses", [])
        restarts += sum(c.get("restartCount", 0) for c in statuses)
        if phase == "Succeeded":
            continue
        if phase != "Running" or not all(c.get("ready") for c in statuses):
            bad.append(p["metadata"]["name"])
    running = sum(1 for p in pods if p["status"]["phase"] == "Running")
    record("all pods healthy", not bad, f"{running} running + ready, bootstrap Job completed, "
           f"{restarts} restarts" + (f"; not ready: {bad}" if bad else ""))


def analyst_headers(password: str) -> dict:
    user = sh("grep -E '^ANALYST_USERNAME=' .env | cut -d= -f2-").strip("'\"")
    status, body = http("POST", "/v1/auth/login", {"username": user, "password": password})
    assert status == 200, f"login {status}"
    return {"Authorization": f"Bearer {body['access_token']}"}


def checker_approve(case_id: str, password: str) -> None:
    status, body = http("POST", "/v1/auth/login", {"username": CHECKER, "password": password})
    assert status == 200, f"checker login {status}"
    status, body = http("POST", f"/v1/cases/{case_id}/check", {"decision": "approve"},
                        {"Authorization": f"Bearer {body['access_token']}"})
    assert status == 200 and body["status"] == "approved", f"check {status} {body}"


def case_of(case_id: str, auth: dict) -> dict:
    status, body = http("GET", f"/v1/cases/{case_id}", headers=auth)
    assert status == 200, f"get case {status}"
    return body


def check_end_to_end(auth: dict, checker_password: str) -> None:
    try:
        case_id = file_complaint()
        case = wait(lambda: (c := case_of(case_id, auth))["status"] in TERMINAL and c, 240)
        assert case, "case did not finish in 4 min"
        assert case["status"] == "awaiting_approval", f"case ended {case['status']}: {case.get('needs_human_reasons')}"
        status, body = http("POST", f"/v1/cases/{case_id}/approve", headers=auth)
        assert status == 200 and body["status"] == "pending_checker", f"approve {status} {body}"
        checker_approve(case_id, checker_password)  # over Rs 10,000: a second person

        def resolved():
            s, mine = http("GET", "/intake/customers/201/complaints")
            c = next(x for x in mine if x["case_id"] == case_id)
            return c if c["status"] == "Resolved" and len(c["messages"]) == 3 else None
        mine = wait(resolved, 60)
        assert mine, "status messages did not reach Registered → In progress → Resolved"
        hooks = json.loads(kc("exec deploy/gateway-api -- python -c \"import urllib.request; "
                              "print(urllib.request.urlopen('http://mock-bank:8000/v1/webhooks/received').read().decode())\""))
        assert any(h["case_id"] == case_id for h in hooks), "signed webhook not received by the mock bank"
        draft = case["draft"]["draft"]
        record("one complaint end to end through ingress", True,
               f"{case_id}: ingress → frontend → gateway → queue → worker (mock LLM, real ml-service, bank, "
               f"RBI retrieval) → awaiting_approval (cites {', '.join(draft['citations'])}) → maker → checker approved → "
               "customer email (console) + 3 status messages + signed webhook accepted by mock bank")
    except Exception as exc:  # noqa: BLE001
        record("one complaint end to end through ingress", False, str(exc)[:300])


def check_self_heal(auth: dict) -> None:
    """Two kinds of death, with a backlog keeping the worker busy:
    a) crash: SIGKILL the worker process (from the kind node, like the OOM killer) right after it
       reserves a job. The job is orphaned (reserved, never acknowledged). Kubernetes restarts the
       container; the job must be reclaimed after its lease (QUEUE_LEASE_S=60), acknowledged, and
       its case finished exactly once.
    b) delete: delete the worker pod; the Deployment must create a new pod that becomes Ready.
    Then the whole backlog must finish."""
    name = "kill a pod → it self-heals"
    q = "riq:q:pipeline"

    def workers() -> list[dict]:
        return json.loads(kc("get pods -l app.kubernetes.io/name=pipeline-worker -o json"))["items"]

    def ready(p: dict) -> bool:
        return bool(p["status"].get("containerStatuses")) and all(c.get("ready") for c in p["status"]["containerStatuses"])

    def redis(cmd: str) -> str:
        return kc(f"exec deploy/redis -- redis-cli {cmd}")
    try:
        backlog = [file_complaint(f"Complaint {i} ({secrets.token_hex(3)}): on 20 Nov 2026 my UPI payment of "
                                  f"Rs {1000 + i * 37:,} to shop{i}@okhdfc was debited but never credited.", None)
                   for i in range(40)]
        orphans: list[str] = []
        for attempt in range(1, 6):  # catch the worker while it holds a job
            kc(f"exec deploy/redis -- sh -c 'for i in $(seq 1200); do [ -n \"$(redis-cli LINDEX {q}:processing 0)\" ] "
               "&& exit 0; sleep 0.02; done; exit 1'", timeout=90)
            sh("docker exec resolveiq-control-plane pkill -9 -f 'python -m app.worker'", check=False)
            time.sleep(1)
            orphans = redis(f"LRANGE {q}:processing 0 -1").split()
            if orphans:
                break
            log(f"attempt {attempt}: the worker was between jobs when it died; trying again")
            wait(lambda: any(ready(p) for p in workers()) or None, 180)
        assert orphans, "could not catch the worker holding a job in 5 attempts"
        killed_at = time.time()
        orphan_cases = [json.loads(redis(f"HGET {q}:job:{j} payload"))["case_id"] for j in orphans]
        log(f"SIGKILLed the worker on attempt {attempt}; orphaned jobs {orphans} ({orphan_cases})")

        def acked():
            reserved = redis(f"LRANGE {q}:processing 0 -1").split()
            return (not set(orphans) & set(reserved)
                    and all(redis(f"HGET {q}:job:{j} state") == "done" for j in orphans)) or None
        assert wait(acked, 300, every=5), f"orphaned jobs {orphans} were not reclaimed and acknowledged"
        took = time.time() - killed_at
        restarts = sum(c.get("restartCount", 0) for p in workers() for c in p["status"].get("containerStatuses", []))
        for c in orphan_cases:
            finished = [a for a in case_of(c, auth)["audit"] if a["action"] in STATUS_ACTIONS]
            assert len(finished) == 1, f"{c} finished {len(finished)} times"

        old = [p["metadata"]["name"] for p in workers()]
        kc(f"delete pod {' '.join(old)} --wait=false")
        new = wait(lambda: [p["metadata"]["name"] for p in workers() if p["metadata"]["name"] not in old
                            and ready(p)] or None, 240)
        assert new, "no replacement pod became Ready after the delete"
        done = wait(lambda: all(case_of(c, auth)["status"] in TERMINAL for c in backlog) or None, 480, every=5)
        assert done, "the backlog did not finish"
        record(name, True, f"(a) worker SIGKILLed while holding job(s) for {', '.join(orphan_cases)}; container "
               f"restarted by Kubernetes ({restarts} restart(s)); the orphan was reclaimed after its lease and "
               f"acknowledged {took:.0f} s later, case finished exactly once. (b) worker pod deleted → "
               f"Deployment created {new[0]} (Ready). All {len(backlog)} backlog cases finished")
    except Exception as exc:  # noqa: BLE001
        record(name, False, str(exc)[:300])


def check_hpa() -> None:
    try:

        def replicas() -> int:
            return int(kc("get deploy pipeline-worker -o jsonpath='{.status.replicas}'") or 0)
        # Start from one worker: start-up CPU can scale it before any load, which proves nothing.
        log("waiting for the worker to be back at 1 replica before the load starts")
        assert wait(lambda: replicas() == 1 or None, 420, every=10), "worker never settled at 1 replica"
        n, start = 0, time.time()
        while time.time() - start < 300 and replicas() < 2:
            for _ in range(5):
                file_complaint(f"Complaint {secrets.token_hex(4)}: on 20 Nov 2026 my UPI payment of Rs 12,000 "
                               f"(ref {UPI_REF}) was debited but never credited. Please refund.", None)
                n += 1
            time.sleep(4)
        got = replicas()
        cpu = kc("get hpa pipeline-worker -o jsonpath='{.status.currentMetrics[0].resource.current.averageUtilization}'",
                 check=False)
        record("HPA scales the worker under load", got >= 2 and n > 0,
               f"{n} complaints in {time.time() - start:.0f} s → worker replicas 1 → {got} (CPU {cpu or '?'} % of request)")
    except Exception as exc:  # noqa: BLE001
        record("HPA scales the worker under load", False, str(exc)[:300])


def check_uninstall() -> None:
    """Everything goes except the backup claim, which the chart keeps on purpose
    (helm.sh/resource-policy: keep, Stage 9) so backups outlive an uninstall."""
    kept = f"persistentvolumeclaim/{BACKUP_PVC}"

    def leftovers() -> list[str]:
        return kc("get all,pvc,ingress,configmap,hpa,job -l app.kubernetes.io/part-of=resolveiq -o name").split()

    def stray_pvs() -> list[str]:  # a PV may stay only if it backs the kept claim
        items = json.loads(sh(f"kubectl --context {CTX} get pv -o json"))["items"]
        return [p["metadata"]["name"] for p in items if p["spec"].get("claimRef", {}).get("name") != BACKUP_PVC]
    try:
        sh(f"helm --kube-context {CTX} uninstall {REL} -n {NS} --wait --timeout 5m", timeout=330)
        ok = bool(wait(lambda: leftovers() == [kept] and not stray_pvs()
                       and not kc("get pods -o name") and "clean", 120))
        detail = (f"no pods, services, jobs, HPA or ingress left; only the backup claim {BACKUP_PVC} kept "
                  "(by design); namespace + Secret then deleted" if ok else
                  f"left: {leftovers()} stray pvs={stray_pvs()} pods={kc('get pods -o name')!r}")
        sh(f"kubectl --context {CTX} delete namespace {NS} --wait --timeout=120s", check=False, timeout=150)
        record("helm uninstall cleans up", ok, detail)
    except Exception as exc:  # noqa: BLE001
        record("helm uninstall cleans up", False, str(exc)[:300])


def table_cell(text: str) -> str:
    """One Markdown table cell: newlines would end the row and a bare | would split it."""
    return " ".join(text.split()).replace("|", "\\|")


def write_result(before: str, after: str) -> None:
    passed = all(ok for _, ok, _ in results)
    rows = "\n".join(f"| {i} | {n} | {'PASS' if ok else 'FAIL'} | {table_cell(d)} |"
                     for i, (n, ok, d) in enumerate(results, 1))
    RESULT_MD.write_text(
        f"# Stage 7 gate result\n\nRun: {datetime.now():%d %b %Y %H:%M} (laptop clock, UTC), `scripts/stage7_gate.sh` on kind "
        f"(1 node). LLM mocked (no Groq), NOTIFY_MODE=console.\n\n| # | Check | Result | Evidence |\n|---|---|---|---|\n"
        f"{rows}\n\n**Gate: {'PASS' if passed else 'FAIL'}** "
        f"({sum(ok for _, ok, _ in results)}/{len(results)}). RIQ-10002 fingerprint before `{before[:24]}…`, after "
        f"`{after[:24]}…`.\n", encoding="utf-8")


def main() -> int:
    def hashed(plain: str) -> str:
        return sh(f"uv run --quiet python -c 'from app.auth import hash_password; "
                  f"print(hash_password(\"{plain}\"))'", cwd=REPO / "services" / "gateway-api")

    password, checker_password = secrets.token_urlsafe(18), secrets.token_urlsafe(18)
    password_hash, checker_hash = hashed(password), hashed(checker_password)
    log("RIQ-10002 fingerprint (real DB, read only)")
    before = fingerprint()
    try:
        phase_cluster_up(password_hash, checker_hash)
        check_install()
        check_pods()
        if results[0][1]:
            auth = wait(lambda: analyst_headers(password), 60)
            check_end_to_end(auth, checker_password)
            check_self_heal(auth)
            check_hpa()
        check_uninstall()
    finally:
        log("stopping the kind node and starting compose again")
        sh("docker stop -t 10 resolveiq-control-plane", check=False)
        compose("start")
        wait(lambda: "healthy" in sh("docker inspect -f '{{.State.Health.Status}}' resolveiq-db", check=False), 120)
    after = fingerprint()
    record("RIQ-10002 unchanged", before == after and bool(before), "md5 of the case row + audit rows identical")
    write_result(before, after)
    print("\n| # | Check | Result |\n|---|---|---|")
    for i, (n, ok, _) in enumerate(results, 1):
        print(f"| {i} | {n} | {'PASS' if ok else 'FAIL'} |")
    passed = all(ok for _, ok, _ in results)
    print(f"STAGE 7 GATE: {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
