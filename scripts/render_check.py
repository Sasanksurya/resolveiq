"""One complaint end to end against the running container, then its memory (render_check.sh)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx

base, container, bank_key, password = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
http = httpx.Client(base_url=base, timeout=600)


def memory(file: str) -> str:
    return subprocess.run(["docker", "exec", container, "cat", f"/sys/fs/cgroup/{file}"],
                          capture_output=True, text=True, check=True).stdout


def mb(value: str | int) -> str:
    return f"{int(value) / 1048576:.0f} MB"


failures: list[str] = []
process_peak = 0  # highest "anon" seen: memory the kernel can't take back, unlike file cache


def sample_process_memory() -> None:
    """One long-running exec: an exec per sample would eat the 0.1 CPU being measured."""
    global process_peak
    loop = ('while :; do while read -r key value; do [ "$key" = anon ] && echo "$value"; done '
            "</sys/fs/cgroup/memory.stat; sleep 2; done")
    with subprocess.Popen(["docker", "exec", container, "sh", "-c", loop], stdout=subprocess.PIPE,
                          text=True) as sampler:
        for line in sampler.stdout:
            process_peak = max(process_peak, int(line))


threading.Thread(target=sample_process_memory, daemon=True).start()


def expect(passed: object, what: str) -> None:
    if not passed:
        failures.append(what)


def timed(label: str, response: httpx.Response, started: float) -> httpx.Response:
    print(f"{label:<28} HTTP {response.status_code}  {time.monotonic() - started:6.1f} s  "
          f"(memory now {mb(memory('memory.current'))})", flush=True)
    return response


t = time.monotonic()
filed = timed("file complaint", http.post(
    "/v1/complaints", headers={"X-API-Key": bank_key, "Idempotency-Key": str(uuid.uuid4())},
    json={"customer_id": 201, "txn_ref": "UPI684866618892",
          "text": "My name is Asha Verma. On 20 Nov 2026 I paid Rs 12,000 by UPI to freshmart.store@okaxis. The "
                  "amount was debited from my account but the merchant says it was never received. Please reverse it."}), t)
case_id = filed.json()["case_id"]
t = time.monotonic()
token = timed("demo analyst login", http.post("/v1/auth/login", json={"username": "demo", "password": password}),
              t).json()["access_token"]
auth = {"Authorization": f"Bearer {token}"}
t = time.monotonic()
while True:
    case = http.get(f"/v1/cases/{case_id}", headers=auth).json()
    if case["status"] not in ("received", "processing"):
        break
    if time.monotonic() - t > 600:
        raise SystemExit("pipeline did not finish")
    time.sleep(3)
print(f"{'pipeline':<28} {case['status']}  {time.monotonic() - t:6.1f} s after login", flush=True)
verified, retrieval = case.get("verified") or {}, case.get("retrieval") or {}
print(json.dumps({"reasons": case["needs_human_reasons"], "refund": verified.get("refund"),
                  "compensation": verified.get("compensation"), "used_vectors": retrieval.get("used_vectors"),
                  "reranked": retrieval.get("reranked"), "clauses": [c["id"] for c in retrieval.get("clauses", [])],
                  "name_redacted": "Asha" not in case["redacted_text"]}))
expect(case["status"] == "awaiting_approval", "case is awaiting approval")
expect(retrieval.get("used_vectors") and retrieval.get("reranked"), "retrieval used both ONNX models")
t = time.monotonic()
done = timed("approve (maker)", http.post(f"/v1/cases/{case_id}/approve", headers=auth), t)
expect(done.status_code == 200 and done.json()["status"] == "pending_checker", "over the limit: goes to a checker")
checker = http.post("/v1/auth/login", json={"username": "checker", "password": password}).json()["access_token"]
t = time.monotonic()
checked = timed("approve (checker)", http.post(f"/v1/cases/{case_id}/check", json={"decision": "approve"},
                                               headers={"Authorization": f"Bearer {checker}"}), t)
expect(checked.status_code == 200, "checker approves")
t = time.monotonic()
reply = timed("case assistant", http.post(f"/v1/cases/{case_id}/assistant", headers=auth,
                                          json={"question": "Why this amount?"}), t)
expect(reply.status_code == 200, "assistant answers")
time.sleep(15)  # the outbox thread
messages = http.get("/v1/customers/201/complaints", headers={"X-API-Key": bank_key}).json()
sent = [m["status"] for c in messages if c["case_id"] == case_id for m in c["messages"]]
print("status messages delivered:", sent)
expect("Resolved" in sent, "outbox delivered the resolved message")
for path in ("/docs", "/openapi.json", "/metrics"):
    code = http.get(path).status_code
    print(f"{path:<28} HTTP {code}")
    expect(code == 404, f"{path} is off")



def file_one(i: int) -> str:
    text = (f"Complaint {i}: on {10 + i} Nov 2026 my UPI payment of Rs {900 + i} was debited but the shop never "
            "received it. Please reverse it. ") * 3
    response = http.post("/v1/complaints", headers={"X-API-Key": bank_key, "Idempotency-Key": str(uuid.uuid4())},
                         json={"customer_id": 201, "text": text})
    response.raise_for_status()
    return response.json()["case_id"]


burst = int(os.environ.get("BURST") or 0)
if burst:
    print(f"before the burst: peak {mb(memory('memory.peak'))}")
    t, most_processing = time.monotonic(), 0
    with ThreadPoolExecutor(burst) as pool:
        ids = set(pool.map(file_one, range(burst)))
    while True:
        states = [c["status"] for c in http.get("/v1/cases?limit=50", headers=auth).json() if c["case_id"] in ids]
        most_processing = max(most_processing, states.count("processing"))
        if len(states) == burst and not {"received", "processing"} & set(states):
            break
        if time.monotonic() - t > 900:
            raise SystemExit(f"the burst did not finish: {states}")
        time.sleep(2)
    print(f"{burst} complaints at once        all processed after {time.monotonic() - t:.1f} s: {sorted(set(states))}; "
          f"at most {most_processing} seen processing together")
    expect(most_processing <= 2, "at most two pipeline runs at once")

events = dict(line.split() for line in memory("memory.events").splitlines())
stat = dict(line.split() for line in memory("memory.stat").splitlines())
print(f"\nPEAK memory (cgroup)         {mb(memory('memory.peak'))} of 512 MB")
print(f"peak process memory seen     {mb(process_peak)} (the rest is file cache the kernel can drop)")
print(f"now: {mb(memory('memory.current'))} (process memory {mb(stat['anon'])}, file cache {mb(stat['file'])})")
print(f"times the limit was hit: {events['max']}, out-of-memory kills: {events['oom_kill']}")
expect(events["oom_kill"] == "0", "no out-of-memory kill")
print("PASS" if not failures else f"FAIL: {failures}")
sys.exit(1 if failures else 0)
