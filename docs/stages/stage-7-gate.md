# Stage 7 gate result

Run: 07 Dec 2026 23:07 (laptop clock, UTC), `scripts/stage7_gate.sh` on kind (1 node). LLM mocked (no Groq), NOTIFY_MODE=console.

| # | Check | Result | Evidence |
|---|---|---|---|
| 1 | helm install works from scratch | FAIL | 'helm --kube-context kind-resolveiq install riq deploy/helm/resolveiq -n resolveiq --wait --wait-for-jobs --timeout 12m' failed (1): Error: INSTALLATION FAILED: context deadline exceeded
 |
| 2 | all pods healthy | PASS | 8 running + ready, bootstrap Job completed, 3 restarts |
| 3 | helm uninstall cleans up | PASS | no pods, services, jobs, HPA or ingress left; only the backup claim postgres-backups kept (by design); namespace + Secret then deleted |
| 4 | RIQ-10002 unchanged | PASS | md5 of the case row + audit rows identical |

**Gate: FAIL** (3/4). RIQ-10002 fingerprint before `7bf031f8f547e76ccb1b9d8b…`, after `7bf031f8f547e76ccb1b9d8b…`.
