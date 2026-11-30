# Stage 9 gate result

Run: 30 Nov 2026 12:46 (laptop clock), `scripts/stage9_gate.sh`. Compose kept running; throwaway DB `resolveiq_gate9`, Redis DB 9; this branch's services run locally; monitoring as compose project `riq-gate9`; LLM mocked (no Groq); SHADOW_MODE=1.

| # | Check | Result | Evidence |
|---|---|---|---|
| 1 | every service exposes /metrics | PASS | gateway-api (20 metrics), pipeline-worker (15 metrics), notification-service (12 metrics), ml-service (4 metrics); Prometheus: 4/4 targets up; worker JSON logs carry correlation_id RIQ-10001 |
| 2 | Grafana dashboard shows live data | PASS | dashboard 'ResolveIQ' provisioned with 15 panels; 13 show live data through Grafana's Prometheus data source (all 8 core panels). Empty (nothing happened yet): ['5xx error rate', 'LLM fallbacks (1 h)'] |
| 3 | a simulated dead-letter fires an alert email | PASS | job for RIQ-99999901 dead-lettered → riq_dead_letter_size=1 → DeadLetterNotEmpty firing in Alertmanager → webhook → email sent via Gmail SMTP to the allowlisted alert address (NOTIFY_MODE=test) 46 s after the job died |
| 4 | a backup is created | PASS | {"event": "backup_created", "file": "resolveiq-20261130T124558Z.dump", "bytes": 29097778, "objects": 110, "sha256": "dcb11a659fe28d39632c2fb8533154382007b30e4282eae4348c64e15cbeaeb0", "seconds": 12} (checksum verified) |
| 5 | the restore drill matches RIQ-10002 | PASS | RIQ-10002 matches live (case row + 9 audit rows; fingerprint 4608c6548edd...); pg_restore finished without errors in 12 s (RTO for this size); throwaway DB dropped |
| 6 | retention prunes old files | PASS | 10- and 8-day-old dumps (+ .sha256) deleted, 6-day-old kept, new dump kept: ['resolveiq-20261130T124558Z.dump', 'resolveiq-old6d.dump'] |
| 7 | helm lint passes with the backup CronJob | PASS | 1 chart(s) linted, 0 chart(s) failed; 24 objects rendered; CronJob 'postgres-backup' '0 2 * * *' Asia/Kolkata, concurrency Forbid, image pgvector/pgvector:pg17; script ConfigMap identical to scripts/backup/pg_backup.sh; PVC 2Gi kept on uninstall |
| 8 | alert rules pass their promtool unit tests | PASS | 9 rules valid; unit tests SUCCESS (dead-letter, backlog, error rate, fallback spike, RBI breach) |
| 9 | RIQ-10002 unchanged | PASS | case row + audit trail fingerprint identical |

**Gate: PASS** (9/9). RIQ-10002 fingerprint before `4608c6548edd5568f6e9f3e5…`, after `4608c6548edd5568f6e9f3e5…`.

## Restore drill output

```
Restore drill: resolveiq-20261130T124558Z.dump -> riq_restore_drill_20261130124610 (live DB untouched)
PASS  checksum matches resolveiq-20261130T124558Z.dump.sha256
PASS  pg_restore finished without errors in 12 s (RTO for this size)
PASS  RIQ-10002 matches live (case row + 9 audit rows; fingerprint 4608c6548edd...)
PASS  15 tables restored (archive has data for 15)
      riq.cases            restored        1   live        1
      riq.audit_log        restored        9   live        9
      riq.outbox           restored        0   live        0
      bank.customers       restored      201   live      201
      bank.transactions    restored     5218   live     5218
      backup age 0 h (RPO: data written after the backup would be lost)
DRILL PASS
```
