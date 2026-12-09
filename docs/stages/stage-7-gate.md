# Stage 7 gate result

Run: 08 Dec 2026 14:00 (laptop clock, UTC), `scripts/stage7_gate.sh` on kind (1 node). LLM mocked (no Groq), NOTIFY_MODE=console.

| # | Check | Result | Evidence |
|---|---|---|---|
| 1 | helm install works from scratch | PASS | empty namespace → deployed in 43 s (bootstrap Job: seed, migrate, index RBI) |
| 2 | all pods healthy | PASS | 8 running + ready, bootstrap Job completed, 0 restarts |
| 3 | one complaint end to end through ingress | PASS | RIQ-10001: ingress → frontend → gateway → queue → worker (mock LLM, real ml-service, bank, RBI retrieval) → awaiting_approval (cites TAT2019-UPI-4A, TAT2019-POS-2B, TAT2019-IMPS-3A, IOS2026-ESCALATION) → maker → checker approved → customer email (console) + 3 status messages + signed webhook accepted by mock bank |
| 4 | kill a pod → it self-heals | PASS | (a) worker SIGKILLed while holding job(s) for RIQ-10003; container restarted by Kubernetes (1 restart(s)); the orphan was reclaimed after its lease and acknowledged 63 s later, case finished exactly once. (b) worker pod deleted → Deployment created pipeline-worker-77dd59495b-xh7lw (Ready). All 40 backlog cases finished |
| 5 | HPA scales the worker under load | PASS | 150 complaints in 127 s → worker replicas 1 → 2 (CPU 101 % of request) |
| 6 | helm uninstall cleans up | PASS | no pods, services, jobs, HPA or ingress left; only the backup claim postgres-backups kept (by design); namespace + Secret then deleted |
| 7 | RIQ-10002 unchanged | PASS | md5 of the case row + audit rows identical |

**Gate: PASS** (7/7). RIQ-10002 fingerprint before `7bf031f8f547e76ccb1b9d8b…`, after `7bf031f8f547e76ccb1b9d8b…`.
