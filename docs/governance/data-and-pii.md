# Data and PII handling

## Data in the system
| Data | Source | Real people? |
|---|---|---|
| Training / eval complaints | Public CFPB database | Public, already anonymised by CFPB |
| Bank customers, accounts, transactions | Mock bank, generated with Faker (`en_IN`, seed 42) | No |
| One test customer (id 201) | `TEST_CUSTOMER_EMAIL` / `TEST_CUSTOMER_PHONE` in `.env` | The developer's own contact, for delivery tests |
| RBI rules | Public RBI circulars (`config/rbi_clauses.yaml`) | No |

## Redaction (before any model or storage)
`riq_pipeline/redact.py` (Presidio + custom Indian recognisers) replaces these entities with numbered placeholders such as `<PERSON_1>`:

`PERSON`, `EMAIL_ADDRESS`, `CREDIT_CARD`, `IN_PAN`, `IN_AADHAAR`, `UPI_VPA`, `IN_IFSC`, `IN_PHONE`, `BANK_ACCOUNT`

* Only the redacted text is stored (`riq.cases.redacted_text`) and sent to the classifier or an LLM; the raw complaint is never stored.
* The case keeps only redaction **counts** (e.g. `{"PERSON": 1}`), never values.
* De-duplication stores identifiers only as keyed HMAC hashes (`DEDUP_HASH_KEY`), so equal values compare equal without being readable.
* Logs and alert emails carry case ids and error types, never complaint text. The customer's email address is looked up from the bank at send time and never stored.

## Optional HawkXDR guard (off by default)
When `HAWKXDR_*` is set, HawkXDR also receives the redacted text a model gets and a redacted copy of its answer. Security events carry case ids, counts, and login accounts and addresses as HMAC pseudonyms whose random key changes at every start. In an end-to-end test on 27 December 2026 none of the planted personal data reached HawkXDR's events, guard rows, other readable tables or logs. That shows it for one made-up complaint; a name the redactor misses would still get through. See [docs/hawkxdr.md](../hawkxdr.md).

## Database access
* The gateway and worker log in as the app role (`RIQ_APP_DB_USER`): no `UPDATE`/`DELETE` on the audit log.
* The mock bank API uses a read-only role (`MOCK_BANK_DB_USER`) with no access to the answer key.

## Notifications
* `NOTIFY_MODE=console` (default) only logs; `test` sends only to `ALLOWED_EMAILS`; `live` has no allowlist.
* `SHADOW_MODE=1` runs everything and sends nothing.
* Status endpoints (`/v1/complaints/{id}/status`, `/v1/customers/{id}/complaints`) return status and messages only: no complaint text, amounts or reply.

## Secrets
Read from environment variables (`.env`, never committed; a Kubernetes Secret in the cluster built by `scripts/k8s_secret.sh`). Bank webhooks are HMAC-signed with `WEBHOOK_SECRET`.

## Retention
Not implemented: cases are kept indefinitely in this demo. A real deployment would need a retention period agreed with the bank's compliance team.
