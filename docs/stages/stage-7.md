# Stage 7 — Microservices and Kubernetes

Goal: the whole ResolveIQ stack installs on a local **kind** cluster with one `helm install`, heals itself when a pod dies, scales the worker under load, and uninstalls cleanly. The cluster has its own Postgres and Redis; your real database and RIQ-10002 are never touched.

Sources: `docs/PROJECT_PLAN.md` (Stage 7 + items deferred from Stage 6), `docs/stages/stage-6.md`, `docker-compose.yml`.

## Decisions

| Topic | Decision | Why |
|---|---|---|
| Cluster | **kind** (1 node), **ingress-nginx** and **metrics-server** installed by `scripts/k8s_up.sh`. | Free, runs inside Docker, close to a real cluster. |
| RAM budget (~3.7 GB laptop) | Small requests (10–200 Mi), limits ≤ 1 Gi (ml-service), 1 replica each, HPA worker 1→2. No Ollama in the cluster. While testing, the compose `gateway-api` and `pipeline-worker` are **stopped** (not deleted); compose `db`, `mock-bank` and `ml-service` keep running because the overnight Groq script uses them. | Fits next to the compose stack. |
| LLM | `LLM_PROVIDER=mock` in the cluster: a deterministic model that answers without any network call. | No Groq calls, no quota. |
| Images | One image per Python codebase: `riq-gateway` (gateway, pipeline-worker, notification-service: same code, different command), `riq-ml` (classifier + MiniLM + cross-encoder baked in, no download at start), `riq-mock-bank`, `riq-frontend` (nginx). All multi-stage, non-root (uid 10001), with `/health` or a heartbeat file. | Worker and notifier share the gateway's code; three copies of the same 800 MB image would waste the node's disk and RAM. |
| Notifications | The worker stops sending the outbox (`WORKER_OUTBOX=0`); the **notification-service** deployment sends it (customer emails, status messages, bank webhooks). In the cluster `NOTIFY_MODE=console`. | One job per service; nothing leaves the laptop from the cluster. |
| Secrets | `scripts/k8s_secret.sh` builds a K8s Secret from `.env` (`kubectl create secret --dry-run | apply`). Never written to the repo. The cluster's own DB passwords are generated. | Same values as compose, no secret in git. |
| Database bootstrap | A Helm `post-install` Job: migrate the `riq` schema, seed the mock bank, index the RBI clauses. | `helm install` works on an empty cluster. |
| Webhook | `POST /v1/webhooks/complaint-update` on the mock bank. Body signed with **HMAC-SHA256** (`X-RIQ-Signature: t=<unix>,v1=<hex>`, 5-minute replay window). Sent from the outbox with retries → dead-letter. | One signed, retried delivery path. |

## Sessions

### Session 1 — Production images *(done 30 Nov)*
Multi-stage Dockerfiles (build venv in one stage, copy only the venv + code into a slim runtime), `.dockerignore`, non-root, `/health` on HTTP services, a heartbeat file for the worker and notifier. New: `LLM_PROVIDER=mock`, `WORKER_OUTBOX`, `python -m app.notifier_service`, frontend nginx image.
**Done when:** all four images build and the unit tests still pass.

### Session 2 — Helm chart + Secret *(done 30 Nov; the first install overloaded the 3.8 GB laptop, see learning log)*
`deploy/helm/resolveiq`: gateway, pipeline-worker, ml-service, mock-bank, notification-service, frontend, Postgres (pgvector), Redis, bootstrap Job. `scripts/k8s_up.sh` (kind + ingress + metrics-server + image load), `scripts/k8s_secret.sh`.
**Done when:** `helm install` on a new cluster gives all pods Ready.

### Session 3 — Probes, limits, HPA, ingress *(done 30 Nov)*
Liveness/readiness (and startup for ml-service) probes, requests/limits on every container, HPA on the worker (CPU 60 %, 1→2), ingress `riq.localhost` → frontend `/`, gateway `/v1`, `/health`.
**Done when:** a complaint posted through the ingress is processed.

### Session 4 — Deferred from Stage 6 *(done 30 Nov)*
Signed bank webhook with retries + dead-letter, `GET /v1/complaints/{case_id}/status` (customer-safe status + message), status messages (Registered / In progress / Resolved) written to the outbox, "My complaints" page in the frontend.
**Done when:** tests cover signature, replay window, retries → dead letter, and the status endpoint.

### Session 5 — Gate check *(PASS 30 Nov)*
`scripts/stage7_gate.sh` prints PASS/FAIL for:
1. `helm install` works from scratch
2. all pods healthy
3. one complaint end to end through the ingress
4. kill a pod → it self-heals (and the case resumes)
5. HPA scales the worker under load
6. `helm uninstall` cleans up
7. RIQ-10002 unchanged

**Gate:** all seven PASS, result recorded below, boxes ticked in `docs/PROJECT_PLAN.md`.

## Gate result (30 Nov 2026): **PASS**, 7/7

Run with `scripts/stage7_gate.sh` (full evidence: [stage-7-gate.md](stage-7-gate.md)). LLM mocked (`LLM_PROVIDER=mock`), `NOTIFY_MODE=console`, compose stopped while the cluster ran and started again after.

| # | Check | Result |
|---|---|---|
| 1 | `helm install` works from scratch | PASS |
| 2 | all pods healthy (0 restarts) | PASS |
| 3 | one complaint end to end through the ingress (→ approved → email, 3 status messages, signed webhook) | PASS |
| 4 | worker SIGKILLed mid-job → container restarted, orphaned job reclaimed after its lease, case finished once; pod deleted → replaced | PASS |
| 5 | HPA scales the worker 1 → 2 under load | PASS |
| 6 | `helm uninstall` leaves nothing behind | PASS |
| 7 | RIQ-10002 unchanged | PASS |

**Rerun 8 Dec 2026: PASS, 7/7** (install 85 s). The Stage 9 backup claim added on 30 Nov had broken check 1: only the 02:00 CronJob used it, so it stayed `Pending` and `helm install --wait` timed out. The bootstrap Job now mounts it too.

Not built in Stage 7 (still open in the plan): the Python SDK and the shadow-mode flag. The OpenAPI spec is the gateway's generated `/openapi.json`.
