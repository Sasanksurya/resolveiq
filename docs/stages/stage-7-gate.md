# Stage 7 gate result

Run: 30 Nov 2026 11:16 (laptop clock, UTC), `scripts/stage7_gate.sh` on kind (1 node). LLM mocked (no Groq), NOTIFY_MODE=console.

| # | Check | Result | Evidence |
|---|---|---|---|
| 1 | helm install works from scratch | PASS | empty namespace → deployed in 65 s (bootstrap Job: seed, migrate, index RBI) |
| 2 | all pods healthy | PASS | 8 running + ready, bootstrap Job completed, 0 restarts |
| 3 | one complaint end to end through ingress | PASS | RIQ-10001: ingress → frontend → gateway → queue → worker (mock LLM, real ml-service, bank, RBI retrieval) → awaiting_approval (cites TAT2019-UPI-4A, TAT2019-POS-2B, TAT2019-IMPS-3A, IOS2021-ESCALATION) → approved → customer email (console) + 3 status messages + signed webhook accepted by mock bank |
| 4 | kill a pod → it self-heals | PASS | (a) worker SIGKILLed while holding job(s) for RIQ-10004; container restarted by Kubernetes (1 restart(s)); the orphan was reclaimed after its lease and acknowledged 64 s later, case finished exactly once. (b) worker pod deleted → Deployment created pipeline-worker-5df884f6cb-nzhvz (Ready). All 40 backlog cases finished |
| 5 | HPA scales the worker under load | PASS | 195 complaints in 165 s → worker replicas 1 → 2 (CPU 66 % of request) |
| 6 | helm uninstall cleans up | PASS | no pods, services, PVCs, PVs, jobs, HPA or ingress left; namespace + Secret then deleted |
| 7 | RIQ-10002 unchanged | PASS | md5 of the case row + audit rows identical |

**Gate: PASS** (7/7). RIQ-10002 fingerprint before `4608c6548edd5568f6e9f3e5…`, after `4608c6548edd5568f6e9f3e5…`.
