# Runbook: Groq outage (LLM down, slow or rate-limited)

**Alerts:** `LLMFallbackSpike` (warning), `CircuitBreakerOpen` (warning), `LLMAllModelsFailing` (critical); later possibly `DeadLetterNotEmpty`.
**What the system already does:** each model gets one retry with a `GROQ_TIMEOUT_S` (10 s) timeout, then the next model in the chain (`GROQ_MODEL` → `GROQ_FALLBACK_MODEL` → Ollama if `OLLAMA_ENABLED=1`). After `LLM_BREAKER_FAILURES` (3) failures a model's circuit breaker opens and it is skipped for `LLM_BREAKER_RESET_S` (60 s), so a dead provider costs microseconds, not 20 s per case. When every model fails the case goes to `needs_human` with a manual-reply reason. **No customer gets an unchecked reply**: every draft still needs an analyst's approval.
**Customer impact:** slower replies; analysts write more replies by hand.

## 1. Confirm (2 min)

- Grafana → *LLM p95 latency by model*, *LLM fallbacks (1 h)*, *Circuit breakers* (`llm:<model>` = 2 means open).
- https://groqstatus.com (Groq's status page).
- Worker logs: `docker logs resolveiq-pipeline-worker 2>&1 | jq -c 'select(.event == "llm_call" and .outcome != "ok")' | tail`
  - `call_failed ... 429` → rate limit (free tier: requests or tokens per minute/day).
  - `call_failed ... Timeout` → slow or down.
  - `invalid` → the model answers but not in the schema (a model change on Groq's side).

## 2. Decide

| Situation | Do |
|---|---|
| Only the main model fails, fallback works | Nothing. Watch `LLMFallbackSpike`; replies continue from the fallback. |
| Rate limit (429) | Stop batch jobs that use the same key (the overnight eval script). Limits reset per minute / per day. |
| Both Groq models down, outage > 30 min | Optional: start Ollama on the host and set `OLLAMA_ENABLED=1`, restart the worker (adds a local third model; slow on a laptop). |
| Long outage | Let cases go to `needs_human`; analysts reply by hand in the console. Tell the bank's complaint desk that replies are manual today. |
| `invalid` replies after a Groq model update | Set `GROQ_MODEL` to the fallback model for now; run the eval (`llm-eval` workflow) before switching back. |

Never switch production to `LLM_PROVIDER=mock`: its replies are canned, for tests only.

## 3. Recover

Breakers close on their own after a successful trial call. Cases that went to `needs_human` during the outage stay with the analysts; any dead-lettered jobs can be requeued ([dead-letter.md](dead-letter.md)). Check the RBI panel: nothing should be near 25 days because of the outage.

## 4. Afterwards

Record start/end, number of cases handled manually, and fallback count in the incident log (postmortem template: what happened, impact, detection time, what helped, what to change).
