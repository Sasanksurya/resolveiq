# resolveiq — Python SDK

A small client for the ResolveIQ complaint API. One dependency (`httpx`).

```bash
pip install ./sdk/python          # from the repo (not on PyPI)
```

## File a complaint and follow it

```python
from resolveiq import ResolveIQ

with ResolveIQ("http://127.0.0.1:8000", api_key="<your BANK_API_KEY>") as riq:
    accepted = riq.complaints.create(
        customer_id=201,
        text="On 20 Nov 2026 I paid Rs 12,000 by UPI (ref UPI684866618892). It was debited but never credited.",
        txn_ref="UPI684866618892",
    )
    print(accepted.case_id, accepted.status)          # RIQ-10043 received

    status = riq.complaints.status(accepted.case_id)  # Registered | In progress | Resolved
    for m in status.messages:
        print(m.at, m.text)

    mine = riq.customers.complaints(201)              # all of one customer's complaints
```

`create()` sends an `Idempotency-Key` (pass your own to make retries safe: the same key never creates a second case). Errors raise `ApiError` with `.status_code` and `.detail`.

## Verify a webhook

ResolveIQ signs each webhook with HMAC-SHA256: `X-RIQ-Signature: t=<unix>,v1=<hex>` over `"<t>.<raw body>"`. Verify the **raw** body before parsing it:

```python
from resolveiq import ResolveIQ, WebhookSignatureError

event = ResolveIQ.webhooks_verify = None  # (see below)

# e.g. in a FastAPI endpoint
body = await request.body()
try:
    event = riq.webhooks.verify(body, request.headers.get("X-RIQ-Signature"), secret=WEBHOOK_SECRET)
except WebhookSignatureError:
    return Response(status_code=401)
print(event["case_id"], event["status"])
```

A signature older than 5 minutes is rejected as a replay.

## Tests

```bash
cd sdk/python && uv run --python 3.12 pytest
```
