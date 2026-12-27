# Model card: LLMs and prompts

## Models

| Role | Model | Where |
|---|---|---|
| Primary | `GROQ_MODEL` (default `qwen/qwen3.8-27b`) | Groq free tier |
| Fallback | `GROQ_FALLBACK_MODEL` (default `openai/gpt-oss-20b`) | Groq free tier (separate quota) |
| Local, optional | Ollama `qwen2.5:3b` (`OLLAMA_ENABLED=1`) | laptop only, never deployed |
| Offline | `LLM_PROVIDER=mock`: deterministic, no network | Kubernetes demo, tests, gates |

Each model sits behind a circuit breaker; when every model fails the case goes to a human ("needs manual reply"). Temperature 0, JSON mode, and every answer must validate against a Pydantic model or it is not used.

## What the LLM is allowed to do
* **Draft** a reply's words. Every amount and date must be copied from code-computed FACTS; `guardrails.py` rejects any other number or date, a missing refund or compensation, a citation not retrieved, or PII. Failing twice sends the case to a human with no draft.
* **Second opinion** on the RBI category when the classifier is unsure.
* **Case assistant:** answer an officer's free-text question about one case. Read-only; requests to change money are refused before any call, and an answer naming an amount code did not compute is discarded. Not covered by the eval gate yet.

It never computes money, never decides a case, and never sends anything: a person approves every reply ([human-in-the-loop.md](human-in-the-loop.md)).

## Prompt card

| Prompt | Version | Used by | Variables |
|---|---|---|---|
| `draft_reply` | **v1** | `riq_pipeline/draft.py` (Draft) | none |
| `classify_second_opinion` | **v1** | `riq_pipeline/classify.py` (SecondOpinion) | categories, issues |
| `case_assistant` | **v1** | `gateway-api/app/assistant.py` (LLMAnswer) | none |

* Stored in `config/prompts/<id>.md`; every locked version's SHA-256 is in `config/prompts/prompts.lock.json` (the version history). Changing the text without bumping `version` fails CI.
* Every LLM call logs prompt id/version/sha, model, tokens in/out and latency (event `llm_call`); each draft stores `prompt` (e.g. `draft_reply@v1`), `model` and `usage` on the case.
* A pull request that changes a prompt runs the `llm-eval` workflow (30-case subset; the gate blocks a worse prompt). New prompts can be tried on live traffic with `SHADOW_MODE=1` (nothing sent).
* Langfuse tracing is optional (`LANGFUSE_ENABLED=1`), off by default.

## Safety
* The complaint is untrusted data inside `<complaint>` tags; the prompt says never to follow instructions in it. Injection phrases are also flagged by code, which sends the case to a human (Stage 4 and 6 gates).
* Only redacted text reaches the LLM.
* Optional: HawkXDR checks each input and answer too, and no decision counts as a block ([docs/hawkxdr.md](../hawkxdr.md)). Off by default. Tested against a real HawkXDR stack with the offline mock model; not with Groq, in Docker or on Render.

## Known limitations
* LLM-as-judge and RAGAS faithfulness runners are not built yet (they need live calls; queued). Until then, reply quality is measured by guardrail pass rate and the scorecard.
* Free-tier daily limits: under load, cases fall back to a human.
