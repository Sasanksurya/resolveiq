# Human-in-the-loop policy

**No reply reaches a customer without a person's approval.** The pipeline drafts; people decide.

## Who
Users with role `analyst` or `manager` (console login, JWT). The bank's system (API key) can file complaints and read status, but cannot approve.

## What only a person can do
| Decision | Endpoint | Allowed from status |
|---|---|---|
| Approve the draft | `POST /v1/cases/{id}/approve` | `awaiting_approval` |
| Edit and approve | `POST /v1/cases/{id}/edit` | `awaiting_approval`, `needs_human` |
| Escalate | `POST /v1/cases/{id}/escalate` | `awaiting_approval`, `needs_human` |

An edited reply goes through the same guardrails as an LLM draft: amounts and dates must match the computed facts. Approving twice is refused (409).

## When the system must hand over (`needs_human`)
* the classifier is below `CLASSIFIER_CONFIDENCE_THRESHOLD` and the second opinion fails;
* the facts can't be verified against the bank;
* the draft fails the guardrails twice, or every LLM fails;
* a prompt injection is suspected;
* a job fails `QUEUE_MAX_ATTEMPTS` times (dead-lettered, alert email to `ALERT_EMAIL`).

## Safety switches
* `NOTIFY_MODE` (console / test / live) and the `ALLOWED_EMAILS` allowlist in test mode.
* `SHADOW_MODE=1`: run everything, send nothing.
* `LLM_PROVIDER=mock`: no external LLM at all.
