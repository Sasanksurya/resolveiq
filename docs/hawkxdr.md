# HawkXDR guard (optional, off by default)

[HawkXDR](https://github.com/Sasanksurya/hawkxdr) is a separate security platform. When it is configured, ResolveIQ asks it about text before a model sees it and about the model's answer before anyone uses it, and sends it a few security events. It is an extra layer: every existing guardrail still runs.

**Tested so far:** unit tests against a fake HawkXDR server on localhost. It has not been run against a real HawkXDR server, in Docker, or on the live site.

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

## Limits

- **Redaction is not perfect.** HawkXDR receives the same redacted text the model does. A name the redactor misses reaches both.
- **HawkXDR's personal-data rules will rarely fire,** because it only sees redacted text. `guardrails.py` and the assistant's safety check still cover that.
- **The assistant's case facts are not checked,** only the question and the answer. The facts come from the bank and from code, plus the stored draft.
- **Addresses can be shared.** Behind a proxy (as on Render) every visitor may have the same address, so HawkXDR may see many people's failed logins as one source.
- **Building needs the HawkXDR repository to be public.** The SDK is downloaded from GitHub at commit `d4f378b`, and its SHA-256 is in the `uv.lock` files.

## Code and tests

- `services/pipeline-worker/riq_pipeline/hawkxdr.py`: settings, the wrapper, the events
- `services/pipeline-worker/riq_pipeline/hawkxdr_client.py`: the bridge to the async SDK
- `services/pipeline-worker/tests/fake_hawkxdr.py`: the fake server

```bash
cd services/pipeline-worker && uv run pytest tests/test_hawkxdr.py
```

```bash
cd services/gateway-api && uv run pytest tests/test_hawkxdr.py
```

Metrics when on: `riq_hawkxdr_checks_total` and `riq_hawkxdr_events_total`.
