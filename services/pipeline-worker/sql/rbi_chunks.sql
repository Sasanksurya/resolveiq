-- RBI clause chunks for hybrid retrieval (vectors here; BM25 runs in Python over
-- the same rows). Rebuilt by `uv run python -m riq_pipeline.index_rbi`.
-- Source of truth is config/rbi_clauses.yaml; this table is a derived index.
-- This file only creates the table. Later changes to it go in sql/migrations/.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS riq;

CREATE TABLE IF NOT EXISTS riq.rbi_chunks (
    id           TEXT PRIMARY KEY,           -- e.g. TAT2019-UPI-4A
    rule         TEXT        NOT NULL CHECK (rule IN ('TAT_2019', 'LIABILITY_2017', 'IOS_2021')),
    doc_title    TEXT        NOT NULL,
    para         TEXT        NOT NULL,
    url          TEXT        NOT NULL,
    text         TEXT        NOT NULL,
    verbatim     BOOLEAN     NOT NULL,       -- false = our paraphrase, never quote it
    embedding    vector(384) NOT NULL,       -- all-MiniLM-L6-v2, normalised
    embed_model  TEXT        NOT NULL,
    content_hash TEXT        NOT NULL,       -- sha256 of the embedded text; skip unchanged rows
    indexed_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS rbi_chunks_embedding_idx
    ON riq.rbi_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS rbi_chunks_rule_idx ON riq.rbi_chunks (rule);
