# HawkXDR guard (optional, off by default)

[HawkXDR](https://github.com/Sasanksurya/hawkxdr) is a separate security platform. When it is configured, ResolveIQ asks it about text before a model sees it and about the model's answer before anyone uses it, and sends it a few security events. It is an extra layer: every existing guardrail still runs.

**Tested so far:** unit tests against a fake HawkXDR server, and one end-to-end test against a real HawkXDR stack on a laptop ([results](#end-to-end-test-27-december-2026)). **Not tested:** Groq, ResolveIQ in Docker, and Render.

## Turn it on

Set these in `.env` (names only in `.env.example`), then restart the gateway and the worker:

| Variable | Notes |
|---|---|
| `HAWKXDR_URL` | `https://`, unless the server is on this machine or the same Docker network |
| `HAWKXDR_API_KEY` | needs the scopes `guard:check` and `events:write` |
| `HAWKXDR_KEY_ID` | |
| `HAWKXDR_SIGNING_SECRET` | signs every request |
| `HAWKXDR_TIMEOUT_S` | optional, default 2 seconds |

- **None set:** off.
- **All four set:** on.
- **Only some set:** the app refuses to start and names the missing ones, so a half-configured guard can't look like a working one.

`docker-compose.yml` passes them to the gateway and the worker. The Helm chart and `render.yaml` don't mention them.

## What is checked

All three model calls go through one wrapper (`GuardedLLM`): the classifier's second opinion, the draft reply and the case assistant.

1. **Before the model:** the redacted complaint, or the officer's redacted question.
2. **After the model:** a redacted copy of the validated answer.

| HawkXDR says | What happens |
|---|---|
| allow | continue |
| alert | continue, with a warning in the log |
| block | the text is not sent, or the answer is not used |
| nothing usable: down, too slow, refused key, server error, unreadable reply | same as block |
| its policy engine failed | same as block, even if HawkXDR is set to fail open |
| allow, because its kill switch or dry run is on | continue, with a warning in the log |

"Same as block" for a **complaint** means the case goes to human review with the reason and its computed facts. For the **case assistant** it means a fixed message; summary, compensation and similar cases are written by code and still work.

## Events

| Event | When | What it holds |
|---|---|---|
| `auth.login`, `auth.login_failed` | console sign-in | scrambled account and address |
| `ai.input` | ResolveIQ's own injection check flagged a complaint | case id, number of phrases |
| `ai.output` | ResolveIQ's own checks rejected a draft or an assistant answer | case id, number of problems |

- Account and address are HMAC values made with a random key that changes at every start. HawkXDR can count repeated failures but can't read who it was.
- Events are sent in the background. If HawkXDR is slow or down they are dropped, and logins and cases carry on.
- Guard checks are not sent again as events: HawkXDR records its own decisions.

## Off mode

With no settings, `guarded()` returns the same chain object it was given. Tests start a fresh process and confirm that the SDK is not imported, no thread is started and no connection is made.

Memory after building the gateway's pipeline with the offline model, without loading spaCy (laptop, 5 runs each, 27 Dec 2026):

| | Resident memory | Modules loaded |
|---|---|---|
| `main` | 119.5–120.5 MB | 1579 |
| this branch, off | 119.6–120.6 MB | 1580 (`riq_pipeline.hawkxdr`) |
| this branch, on | 127.2–128.4 MB | 1599 |

This was not measured in the Render image.

## End-to-end test, 27 December 2026

`scripts/hawkxdr_e2e.py` ran against a local HawkXDR stack (its repository at `41476c6`; the SDK stays pinned to `d4f378b`, whose source is the same).

- **Real:** ResolveIQ's production wiring, guard, SDK client, redaction, LangGraph pipeline, case assistant and login route; HawkXDR's API, rules, workers and database.
- **Stand-ins:** the offline mock model, and the unit tests' fake bank, classifier and clause store. No ResolveIQ container, database or queue ran.

Results of the last run (19 of 19 checks passed):

| Step | Result |
|---|---|
| Normal complaint through classification and drafting | 4 checks allowed, model asked twice, draft waits for approval |
| Injection that ResolveIQ's own check also knows | blocked by `prompt_injection.instruction_override`, human review, model not asked |
| Injection that ResolveIQ's own check misses | blocked by the same rule, human review, model not asked |
| Assistant, injection question | blocked by the same rule, fixed message, model not asked |
| Assistant, normal question | allowed and passed to the model; the mock model can't answer free text, so no answer was shown |
| Five failed logins | exactly one `brute_force_login` incident (high, 5 items), seen after 6 s |
| Personal data in HawkXDR | none of the planted name, phone, email, UPI ID, username, address or passwords in 6 events, 9 guard rows, 31 tables and 58 log lines |
| Text HawkXDR received | SHA-256 of all 9 texts matches its guard rows: only redacted text was sent |
| HawkXDR unreachable (closed port) | complaint to human review with its computed facts, assistant shows the fixed message, login works as usual |
| Key and secret revoked | none left active; the next complaint was refused (`http_401`) and went to human review |
| ResolveIQ's logs | no key or secret at any level; no planted value at INFO, the level production uses |

Guard checks took 34 ms (median) and 173 ms (slowest). That is 8 checks on one laptop, not a benchmark.

### What went wrong on the way

It took four runs. In three of them, HawkXDR's policy engine missed its own 0.1-second limit on one check.

| Run | Checks | Engine late | Outcome |
|---|---|---|---|
| 1 | 5 | 1 | **Failed.** The normal complaint was the first check after a quiet spell, and went to human review. The script then stopped on a bug of its own. |
| 2 | 9 | 1 | **Failed.** An injection was stopped by the late engine, not by the rule. The script then stopped on a second bug. |
| 3 | 8 | 0 | **18 of 19.** The planted name, phone and email were in ResolveIQ's debug log. The `presidio-analyzer` library writes them at DEBUG; ResolveIQ logs at INFO and has no setting to lower it. |
| 4 | 9 | 1 | **19 of 19.** One step was repeated because the engine was late. |

After run 2 the script was changed to repeat a step (3 tries at most) when the engine is late, and to report it. After run 3 it was changed to judge the log at INFO and to report the debug finding. ResolveIQ's code did not change between runs.

### Not tested

- **Groq:** no real model answered, so nothing here says how a real answer fares.
- **Docker:** ResolveIQ ran as a local process, not in its containers.
- **Render:** the live site has never run with HawkXDR on.
- Also only covered by the fake server: a blocked *answer*, alerts, the kill switch and dry run.

### Run it again

Needs a healthy HawkXDR stack at `http://127.0.0.1:8000`. It makes a throwaway organization and revokes its key and secret at the end. HawkXDR has no command to delete an organization, so each run leaves one behind, with one open incident.

```bash
cd services/gateway-api && .venv/bin/python ../../scripts/hawkxdr_e2e.py
```

## Limits

- **A normal complaint can go to human review because HawkXDR was slow.** Its policy engine has a 0.1-second limit, and a missed limit counts as a block here. The limit was missed in 3 of the 31 checks above; one of the three was a normal complaint. Nothing is lost and nothing unchecked passes, but a person has to write that reply. ResolveIQ does not retry a check today; HawkXDR's limit is its `OPA_TIMEOUT_SECONDS` setting.
- **Redaction is not perfect.** HawkXDR receives the same redacted text the model does. A name the redactor misses reaches both.
- **HawkXDR's personal-data rules will rarely fire,** because it only sees redacted text. `guardrails.py` and the assistant's safety check still cover that.
- **The assistant's case facts are not checked,** only the question and the answer. The facts come from the bank and from code, plus the stored draft.
- **Addresses can be shared.** Behind a proxy (as on Render) every visitor may have the same address, so HawkXDR may see many people's failed logins as one source.
- **Building needs the HawkXDR repository to be public.** The SDK is downloaded from GitHub at commit `d4f378b`, and its SHA-256 is in the `uv.lock` files.

## Code and tests

- `services/pipeline-worker/riq_pipeline/hawkxdr.py`: settings, the wrapper, the events
- `services/pipeline-worker/riq_pipeline/hawkxdr_client.py`: the bridge to the async SDK
- `services/pipeline-worker/tests/fake_hawkxdr.py`: the fake server
- `scripts/hawkxdr_e2e.py`: the end-to-end test against a real stack

```bash
cd services/pipeline-worker && uv run pytest tests/test_hawkxdr.py
```

```bash
cd services/gateway-api && uv run pytest tests/test_hawkxdr.py
```

Metrics when on: `riq_hawkxdr_checks_total` and `riq_hawkxdr_events_total`.
