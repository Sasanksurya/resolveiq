"""Versioned SQL migrations for tables this package owns (sql/migrations/NNN_name.sql).

Each file runs once, in file-name order. riq.schema_migrations records what has run.
Needs the admin database user, like app.migrate and index_rbi.
"""

from __future__ import annotations

from pathlib import Path

import psycopg
from psycopg.rows import tuple_row

MIGRATIONS = Path(__file__).resolve().parents[1] / "sql" / "migrations"
LEDGER = ("CREATE TABLE IF NOT EXISTS riq.schema_migrations ("
          "version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")


def apply(conn: psycopg.Connection, folder: Path = MIGRATIONS) -> list[str]:
    """Run the migrations not yet recorded, all in one transaction. Returns the ones just run."""
    ran: list[str] = []
    with conn.transaction():
        # Two processes starting together must not run the same file twice.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('riq.schema_migrations'))")
        conn.execute(LEDGER)
        rows = conn.cursor(row_factory=tuple_row).execute("SELECT version FROM riq.schema_migrations").fetchall()
        done = {row[0] for row in rows}
        for path in sorted(folder.glob("*.sql")):
            if path.stem in done:
                continue
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO riq.schema_migrations (version) VALUES (%s)", (path.stem,))
            ran.append(path.stem)
    return ran
