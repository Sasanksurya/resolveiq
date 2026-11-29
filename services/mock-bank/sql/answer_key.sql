-- Answer key for the planted mistakes. Lives in its own schema ("bank_eval",
-- or "bank_test_eval" in pytest), NOT in the bank schema the API reads, so the
-- pipeline under evaluation cannot see it through the API's search_path.
-- No foreign keys: the bank schema is dropped and rebuilt on every seed.
-- Every amount here is computed in Python (plant.py), never in SQL or an LLM.

CREATE TABLE answer_key (
    id                   BIGINT PRIMARY KEY,
    txn_ref              TEXT          NOT NULL UNIQUE,  -- the faulty transaction
    related_txn_ref      TEXT,                           -- e.g. the original of a duplicate
    customer_id          BIGINT        NOT NULL,
    account_id           BIGINT        NOT NULL,
    category             TEXT          NOT NULL CHECK (category IN (
                             'UPI_FAILED_NO_CREDIT', 'ATM_NOT_DISPENSED', 'CARD_DUPLICATE',
                             'LOAN_UNDISCLOSED_FEE', 'WRONG_MIN_BALANCE_CHARGE')),
    txn_date             DATE          NOT NULL,         -- T, in IST
    tat_days             INTEGER       CHECK (tat_days > 0),  -- NULL when no RBI TAT applies
    as_of_date           DATE          NOT NULL,         -- delay is counted up to this date
    delay_days           INTEGER       NOT NULL CHECK (delay_days >= 0),
    refund_amount        NUMERIC(14,2) NOT NULL CHECK (refund_amount > 0),
    compensation_amount  NUMERIC(14,2) NOT NULL CHECK (compensation_amount >= 0),
    rule                 TEXT          NOT NULL
);

CREATE INDEX answer_key_category_idx ON answer_key (category);
