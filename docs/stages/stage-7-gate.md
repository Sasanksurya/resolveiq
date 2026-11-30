# Stage 7 gate result

Run: 30 Nov 2026 10:19 IST-local, `scripts/stage7_gate.sh` on kind (1 node). LLM mocked (no Groq), NOTIFY_MODE=console.

| # | Check | Result | Evidence |
|---|---|---|---|
| 1 | helm install works from scratch | PASS | empty namespace → deployed in 97 s (bootstrap Job: seed, migrate, index RBI) |
| 2 | all pods healthy | PASS | 8 running + ready, bootstrap Job completed, 0 restarts |
| 3 | one complaint end to end through ingress | FAIL | case ended needs_human: ['LLM second opinion failed twice: all models failed: mock-llm: no canned answer for SecondOpinion'] |
| 4 | kill a pod → it self-heals | PASS | worker pipeline-worker-5df884f6cb-shxlx force-killed mid-case; Deployment started pipeline-worker-5df884f6cb-sfbn6; RIQ-10002 resumed and finished once (needs_human) |
| 5 | HPA scales the worker under load | PASS | 65 complaints in 88 s → worker replicas 1 → 2 (CPU 171 % of request) |
| 6 | helm uninstall cleans up | PASS | no pods, services, PVCs, PVs, jobs, HPA or ingress left; namespace + Secret then deleted |
| 7 | RIQ-10002 unchanged | PASS | md5 of the case row + audit rows identical |

**Gate: FAIL** (6/7). RIQ-10002 fingerprint before `4608c6548edd5568f6e9f3e5…`, after `4608c6548edd5568f6e9f3e5…`.
