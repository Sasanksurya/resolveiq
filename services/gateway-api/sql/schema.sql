-- ResolveIQ case store. Applied by `uv run python -m app.migrate` (admin user).
-- Only redacted text is stored: raw complaint text and the redaction map never
-- reach this database (or the LangGraph checkpoints in riq_graph).
-- Placeholder {app_role} is filled in by migrate.py (a validated identifier).

CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS riq;
CREATE SCHEMA IF NOT EXISTS riq_graph;   -- LangGraph checkpoint tables

CREATE SEQUENCE IF NOT EXISTS riq.case_seq START 10001;

CREATE TABLE IF NOT EXISTS riq.cases (
    case_id             TEXT PRIMARY KEY,                 -- e.g. RIQ-10001
    customer_id         BIGINT      NOT NULL,
    txn_ref             TEXT,                             -- as sent by the bank, if any
    source_client       TEXT        NOT NULL,             -- which API client filed it
    status              TEXT        NOT NULL CHECK (status IN (
                            'received', 'processing', 'awaiting_approval', 'needs_human',
                            'approved', 'edited_and_approved', 'escalated')),
    redacted_text       TEXT        NOT NULL,
    redaction_counts    JSONB       NOT NULL DEFAULT '{}',  -- e.g. {"PERSON": 1}; never values
    rbi_category        TEXT,
    urgency             TEXT,
    txn_refs            JSONB       NOT NULL DEFAULT '[]',  -- refs found in text + request
    classification      JSONB,
    dedup               JSONB,
    verified            JSONB,
    retrieval           JSONB,
    draft               JSONB,
    needs_human_reasons JSONB       NOT NULL DEFAULT '[]',
    final_reply         TEXT,
    decided_by          TEXT,
    decided_at          TIMESTAMPTZ,
    embedding           vector(384),
    dedup_facts         JSONB,      -- amounts, dates, HMAC-hashed identifiers (never raw values)
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE riq.cases ADD COLUMN IF NOT EXISTS dedup_facts JSONB;  -- added in Stage 5 (hybrid de-dup)
-- UI build: escalation chain and maker-checker (workflow.py). Additive; safe to re-run.
ALTER TABLE riq.cases ADD COLUMN IF NOT EXISTS escalation_level INT NOT NULL DEFAULT 1
    CHECK (escalation_level BETWEEN 1 AND 4);
ALTER TABLE riq.cases ADD COLUMN IF NOT EXISTS maker TEXT;            -- who proposed the reply
ALTER TABLE riq.cases ADD COLUMN IF NOT EXISTS maker_action TEXT;     -- approve | edit
ALTER TABLE riq.cases ADD COLUMN IF NOT EXISTS proposed_reply TEXT;   -- waiting for the checker
ALTER TABLE riq.cases ADD COLUMN IF NOT EXISTS pending_from TEXT;     -- status to go back to if returned
ALTER TABLE riq.cases DROP CONSTRAINT IF EXISTS cases_status_check;
ALTER TABLE riq.cases ADD CONSTRAINT cases_status_check CHECK (status IN (
    'received', 'processing', 'awaiting_approval', 'needs_human', 'pending_checker',
    'approved', 'edited_and_approved', 'escalated'));
CREATE INDEX IF NOT EXISTS cases_status_idx ON riq.cases (status, created_at DESC);
CREATE INDEX IF NOT EXISTS cases_customer_idx ON riq.cases (customer_id, created_at DESC);

-- Append-only: the app role may INSERT and SELECT, never UPDATE or DELETE.
CREATE TABLE IF NOT EXISTS riq.audit_log (
    id          BIGSERIAL PRIMARY KEY,
    case_id     TEXT        NOT NULL REFERENCES riq.cases (case_id),
    actor       TEXT        NOT NULL,       -- 'system', 'bank:<client>', or an analyst username
    action      TEXT        NOT NULL,       -- e.g. received, classified, approved
    before      JSONB,
    after       JSONB,
    at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS audit_case_idx ON riq.audit_log (case_id, id);

CREATE TABLE IF NOT EXISTS riq.idempotency_keys (
    client       TEXT        NOT NULL,
    key          TEXT        NOT NULL,
    body_sha256  TEXT        NOT NULL,
    case_id      TEXT        NOT NULL REFERENCES riq.cases (case_id),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (client, key)
);

-- Stage 6: messages to send, written in the same transaction as the analyst's approval, so
-- a crash between "approved" and "sent" can't lose the message. The body is the case's
-- final_reply and the address is looked up from the bank at send time: no PII is stored here.
CREATE TABLE IF NOT EXISTS riq.outbox (
    id              BIGSERIAL PRIMARY KEY,
    case_id         TEXT        NOT NULL REFERENCES riq.cases (case_id),
    kind            TEXT        NOT NULL,                 -- e.g. customer_reply
    channel         TEXT        NOT NULL,                 -- email
    status          TEXT        NOT NULL DEFAULT 'pending' CHECK (status IN (
                        'pending', 'sent', 'logged', 'blocked', 'dead')),
    attempts        INT         NOT NULL DEFAULT 0,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_error      TEXT,
    sent_at         TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (case_id, kind, channel)                       -- one reply per case, however often approve runs
);
CREATE INDEX IF NOT EXISTS outbox_due_idx ON riq.outbox (next_attempt_at) WHERE status = 'pending';

-- ---------- grants for the app role ----------
GRANT USAGE ON SCHEMA riq, riq_graph TO {app_role};
GRANT SELECT, INSERT, UPDATE ON riq.cases TO {app_role};
GRANT SELECT, INSERT ON riq.audit_log, riq.idempotency_keys TO {app_role};
REVOKE UPDATE, DELETE, TRUNCATE ON riq.audit_log FROM {app_role};
GRANT SELECT, INSERT, UPDATE ON riq.outbox TO {app_role};
GRANT USAGE ON SEQUENCE riq.case_seq, riq.audit_log_id_seq, riq.outbox_id_seq TO {app_role};
GRANT SELECT ON riq.rbi_chunks TO {app_role};
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA riq_graph TO {app_role};
