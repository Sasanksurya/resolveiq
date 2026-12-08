# Human-in-the-loop policy

**No reply reaches a customer without a person's approval.** The pipeline drafts; people decide.

## Who
Users with role `analyst` or `manager` (console login, JWT). The bank's system (API key) can file complaints and read status, but cannot approve.

## What only a person can do
| Decision | Endpoint | Allowed from status |
|---|---|---|
| Approve the draft | `POST /v1/cases/{id}/approve` | `awaiting_approval`, `escalated` |
| Edit and approve | `POST /v1/cases/{id}/edit` | `awaiting_approval`, `needs_human`, `escalated` |
| Checker approves or returns | `POST /v1/cases/{id}/check` | `pending_checker` (role `manager`, never the maker) |
| Escalate one level | `POST /v1/cases/{id}/escalate` | `awaiting_approval`, `needs_human`, `escalated`, or a timed-out run |
| Ask the assistant (read-only) | `POST /v1/cases/{id}/assistant` | any |

An edited reply goes through the same guardrails as an LLM draft: amounts and dates must match the computed facts. Approving twice is refused (409).

## Maker-checker
A reply involving more than `MAKER_CHECKER_LIMIT` rupees (default 10,000; strictly more) needs two people. The first person's approve or edit only moves the case to `pending_checker`; a manager who is not the maker approves it or returns it with a reason. The amount is the one code computed, or any larger amount written in the reply.

## Escalation chain and timeouts
L1 → L2 → Nodal Officer → Principal Nodal Officer, one level per escalation. An escalated case stays open until someone replies. A case still `received`/`processing` after `PIPELINE_STALL_MINUTES` is shown as timed out and may be taken over; nothing is changed automatically.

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
