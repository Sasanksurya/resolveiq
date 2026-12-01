# Postmortem: incident drill, 1 Dec 2026 (Groq off, worker killed)

**Type:** planned drill on the live compose stack (`scripts/incident_drill.sh`). No real customers; no emails sent (drill cases were never approved).
**Result:** PASS 11/11 on the third run (runs 1 and 2 failed on drill-script mistakes, not system faults; see "What went wrong").
**Runbooks used:** [groq-outage.md](../runbooks/groq-outage.md), [dead-letter.md](../runbooks/dead-letter.md).

## Timeline (IST)

| Time | Event |
|---|---|
| ~18:25 | Gateway and worker images rebuilt from `main` (the running containers were from 30 Nov, before Stage 9 metrics); `app.migrate` re-run (idempotent). RIQ-10002 fingerprint `4608c654…` before and after. |
| Phase A | Worker recreated with `GROQ_BASE_URL` pointing at a closed port (`docker-compose.drill.yml`). Complaint filed. Both Groq models failed (connection refused, one retry each: 4 `call_failed` log lines), `riq_llm_fallbacks_total` = 2, case settled in **15 s** as `needs_human` with "LLM second opinion failed twice: all models failed …". No draft was produced. |
| Phase B | Worker recreated with the normal config. New complaint → `awaiting_approval` with a checked draft from **`openai/gpt-oss-20b`**: the main model (qwen) was genuinely rate-limited (429, daily tokens used by the eval cache fill), so the real fallback answered. |
| Phase C | Complaint filed; worker `docker kill`ed after `classified, deduplicated` (status `processing`). Worker restarted at once. The job was picked up again when its queue lease ran out and the case resumed from its LangGraph checkpoint: settled `awaiting_approval` **~307 s** after the kill, audit trail has every step exactly once. |

## Impact

None on real users (drill). In a real outage of the same shape:
- **Groq down:** every new case goes to a human within ~15 s; analysts write replies by hand; no customer gets an unchecked reply. Throughput is fine; the cost is analyst time.
- **Worker crash:** the in-flight case is delayed by up to `QUEUE_LEASE_S` (300 s) plus processing; nothing is lost or done twice.

## Detection

Metrics moved as designed (`riq_llm_fallbacks_total`, `riq_circuit_breaker_state`), and the worker logs one JSON `llm_call` line per failed attempt with the case id. Alert rules (`LLMFallbackSpike`, `LLMAllModelsFailing`) were not watched in this drill because the `monitoring` profile was off; the metrics they read were checked directly.

## What went well

- The LLM chain degraded to the human path instead of crashing or retrying forever; breakers + `max_retries=0` kept it to seconds.
- The fallback model really works: on the day, qwen's daily limit was hit and gpt-oss-20b drafted a reply that passed every guardrail.
- Checkpoint resume after `SIGKILL` produced no duplicate steps.

## What went wrong / surprised us

1. **The live stack was running stale images** (pre-Stage 9: no worker `/metrics`). Nothing rebuilds compose images after a merge.
2. **Recovery after a worker crash takes the full lease (5 min).** A restarted worker doesn't reclaim jobs leased by its dead predecessor; it waits for the lease to expire.
3. Drill-script bugs (fixed): run 1 expected the "manual reply" wording, but with Groq off the case stops earlier, at the classifier's second opinion ("all models failed"), which is the correct behaviour. Run 2 re-filed run 1's complaint and duplicate detection (correctly) caught it; the drill now picks a customer with no case.
4. With Groq off, the *classifier* second opinion is what sends most cases to a human: 97 % of golden complaints ask for one. A Groq outage therefore turns almost all traffic into manual work, not only drafting.

## Actions

| # | Action | Owner | Status |
|---|---|---|---|
| 1 | Rebuild compose images after each merge to `main` (`docker compose build && docker compose up -d`) — add to the README "after pulling" steps | you | open |
| 2 | On worker start-up, requeue jobs whose lease holder is gone (heartbeat older than 2× interval), or lower `QUEUE_LEASE_S` to ~60 s now that the lease has a heartbeat | you | open |
| 3 | When Groq is down, let high-confidence TF-IDF predictions skip the second opinion (classify without LLM) so only drafting is manual | you | open (needs a decision: changes routing) |
| 4 | Run the drill with the `monitoring` profile on, to confirm the alert emails fire | you | open |
| 5 | Take a fresh backup (`scripts/backup_db.sh`): the drill added cases RIQ-10007…10015, so the last dump no longer matches live row counts in the restore drill | you | open |

## Drill output (run 3)

| Check | Result | Detail |
|---|---|---|
| A1 worker running with Groq unreachable | PASS | GROQ_BASE_URL -> closed port |
| A2 case settles without Groq | PASS | RIQ-10013 -> needs_human |
| A3 reason names the LLM outage | PASS | ["LLM second opinion failed twice: all models failed: qwen/qwen3.8-27b: call failed: APIConnectionError: Connection error. | openai/gpt-oss- |
| A4 both models tried and failed (logged) | PASS | 4 call_failed llm_call lines |
| A5 fallback metric moved | PASS | riq_llm_fallbacks_total=2 |
| A6 no unchecked reply | PASS | draft status: none |
| B1 drafting works again | PASS | RIQ-10014 -> awaiting_approval (model openai/gpt-oss-20b; reasons []) |
| C1 worker killed mid-case | PASS | status at kill: processing; audit: received,redacted,classified,deduplicated |
| C2 case resumes and settles | PASS | RIQ-10015 -> awaiting_approval after 307s (QUEUE_LEASE_S=300) |
| C3 settled exactly once (no duplicate audit steps) | PASS | received,redacted,classified,deduplicated,verified,retrieved,drafted,awaiting_approval |
| D1 RIQ-10002 untouched | PASS | 4608c6548edd... |

INCIDENT DRILL: PASS
