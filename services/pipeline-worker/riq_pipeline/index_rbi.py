"""Build the riq.rbi_chunks index from config/rbi_clauses.yaml.

    uv run python -m riq_pipeline.index_rbi

Embeds each clause through ml-service /embed and upserts it. Unchanged clauses
(same content hash and model) are skipped; clauses removed from the YAML are
deleted. Safe to run again at any time.

Uses DATABASE_URL (the admin user locally); Session 4 can switch to an app role.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import numpy as np
import psycopg
from pgvector.psycopg import register_vector

from riq_pipeline import migrations
from riq_pipeline.config import load_env
from riq_pipeline.ml_client import MLClient
from riq_pipeline.rbi_clauses import Clause, load_clauses

log = logging.getLogger(__name__)
DDL = Path(__file__).resolve().parents[1] / "sql" / "rbi_chunks.sql"
EMBED_MODEL = "sentence-transformers/all-MiniLM-L6-v2"


def database_url() -> str:
    load_env()
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL is not set (see .env.example)")
    return url


def connect(url: str | None = None) -> psycopg.Connection:
    conn = psycopg.connect(url or database_url())
    register_vector(conn)
    return conn


def ensure_schema(conn: psycopg.Connection) -> None:
    conn.execute(DDL.read_text(encoding="utf-8"))
    migrations.apply(conn)
    register_vector(conn)  # the vector type may only exist after CREATE EXTENSION


def index(conn: psycopg.Connection, ml: MLClient, clauses: tuple[Clause, ...]) -> dict[str, int]:
    ensure_schema(conn)
    existing = dict(conn.execute("SELECT id, content_hash || '|' || embed_model FROM riq.rbi_chunks").fetchall())
    todo = [c for c in clauses if existing.get(c.id) != f"{c.content_hash()}|{EMBED_MODEL}"]
    vectors = ml.embed([c.search_text() for c in todo]) if todo else []
    with conn.transaction():
        for clause, vector in zip(todo, vectors):
            conn.execute(
                "INSERT INTO riq.rbi_chunks (id, rule, doc_title, para, url, text, verbatim, embedding, "
                "embed_model, content_hash) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (id) DO UPDATE SET rule=EXCLUDED.rule, doc_title=EXCLUDED.doc_title, "
                "para=EXCLUDED.para, url=EXCLUDED.url, text=EXCLUDED.text, verbatim=EXCLUDED.verbatim, "
                "embedding=EXCLUDED.embedding, embed_model=EXCLUDED.embed_model, "
                "content_hash=EXCLUDED.content_hash, indexed_at=now()",
                (clause.id, clause.rule, clause.doc_title, clause.para, clause.url, clause.text,
                 clause.verbatim, np.asarray(vector, dtype=np.float32), EMBED_MODEL, clause.content_hash()))
        removed = conn.execute("DELETE FROM riq.rbi_chunks WHERE NOT (id = ANY(%s))",
                               ([c.id for c in clauses],)).rowcount
    return {"clauses": len(clauses), "embedded": len(todo), "unchanged": len(clauses) - len(todo),
            "removed": removed}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    with connect() as conn:
        stats = index(conn, MLClient.from_env(), load_clauses())
    print(f"riq.rbi_chunks: {stats}")


if __name__ == "__main__":
    main()
