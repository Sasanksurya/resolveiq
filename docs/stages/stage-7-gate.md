# Stage 7 gate result

Run: 30 Nov 2026 09:57 IST-local, `scripts/stage7_gate.sh` on kind (1 node). LLM mocked (no Groq), NOTIFY_MODE=console.

| # | Check | Result | Evidence |
|---|---|---|---|
| 1 | helm install works from scratch | FAIL | 'helm --kube-context kind-resolveiq install riq deploy/helm/resolveiq -n resolveiq --wait --wait-for-jobs --timeout 12m' failed (1): Error: INSTALLATION FAILED: context deadline exceeded
 |
| 2 | all pods healthy | FAIL | 8 running + ready, bootstrap Job completed, 7 restarts; not ready: ['frontend-686bf95478-dgj8w'] |
| 3 | helm uninstall cleans up | PASS | no pods, services, PVCs, PVs, jobs, HPA or ingress left; namespace + Secret then deleted |
| 4 | RIQ-10002 unchanged | PASS | md5 of the case row + audit rows identical |

**Gate: FAIL** (2/4). RIQ-10002 fingerprint before `4608c6548edd5568f6e9f3e5…`, after `4608c6548edd5568f6e9f3e5…`.
