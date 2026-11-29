-- Mock bank schema. Table names are unqualified on purpose: seed.py sets
-- search_path to the target schema ("bank", or "bank_test" in pytest) first.
-- All data here is simulated. Money is NUMERIC(14,2), never float.

CREATE TABLE customers (
    id          BIGINT PRIMARY KEY,
    full_name   TEXT        NOT NULL,
    email       TEXT        NOT NULL UNIQUE,
    phone       TEXT        NOT NULL,
    pan         CHAR(10)    NOT NULL UNIQUE,
    city        TEXT        NOT NULL,
    state       TEXT        NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL
);

CREATE TABLE accounts (
    id              BIGINT PRIMARY KEY,
    customer_id     BIGINT        NOT NULL REFERENCES customers (id),
    account_number  CHAR(12)      NOT NULL UNIQUE,
    ifsc            CHAR(11)      NOT NULL,
    account_type    TEXT          NOT NULL CHECK (account_type IN ('savings', 'current')),
    balance         NUMERIC(14,2) NOT NULL,
    opened_at       TIMESTAMPTZ   NOT NULL
);

CREATE TABLE loans (
    id              BIGINT PRIMARY KEY,
    loan_number     TEXT          NOT NULL UNIQUE,
    customer_id     BIGINT        NOT NULL REFERENCES customers (id),
    account_id      BIGINT        NOT NULL REFERENCES accounts (id),
    loan_type       TEXT          NOT NULL CHECK (loan_type IN ('home', 'personal', 'vehicle')),
    principal       NUMERIC(14,2) NOT NULL CHECK (principal > 0),
    interest_rate   NUMERIC(5,2)  NOT NULL CHECK (interest_rate > 0),
    tenure_months   INTEGER       NOT NULL CHECK (tenure_months > 0),
    emi_amount      NUMERIC(14,2) NOT NULL CHECK (emi_amount > 0),
    start_date      DATE          NOT NULL,
    status          TEXT          NOT NULL CHECK (status IN ('active', 'closed'))
);

CREATE TABLE transactions (
    id            BIGINT PRIMARY KEY,
    txn_ref       TEXT          NOT NULL UNIQUE,
    account_id    BIGINT        NOT NULL REFERENCES accounts (id),
    loan_id       BIGINT        REFERENCES loans (id),
    channel       TEXT          NOT NULL CHECK (channel IN ('UPI', 'ATM', 'CARD', 'LOAN_EMI', 'FEE')),
    direction     TEXT          NOT NULL CHECK (direction IN ('debit', 'credit')),
    amount        NUMERIC(14,2) NOT NULL CHECK (amount > 0),
    status        TEXT          NOT NULL CHECK (status IN ('success', 'failed', 'pending', 'reversed')),
    counterparty  TEXT          NOT NULL,
    description   TEXT          NOT NULL,
    created_at    TIMESTAMPTZ   NOT NULL,
    CHECK ((channel = 'LOAN_EMI') = (loan_id IS NOT NULL))
);

CREATE INDEX transactions_account_created_idx ON transactions (account_id, created_at DESC);
CREATE INDEX accounts_customer_idx ON accounts (customer_id);
CREATE INDEX loans_customer_idx ON loans (customer_id);
