"""Create the riq schema, the app role, grants and LangGraph's checkpoint tables.

    uv run python -m app.migrate            # uses DATABASE_URL (admin)

Run on the host with admin rights, like the mock bank's seed.py. Safe to re-run.
The running gateway logs in as RIQ_APP_DB_USER, which can never alter tables or
change the audit log.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from riq_pipeline import migrations

from app.config import app_role, load_repo_env

SCHEMA_SQL = Path(__file__).resolve().parents[1] / "sql" / "schema.sql"
RBI_CHUNKS_SQL = Path(__file__).resolve().parents[2] / "pipeline-worker" / "sql" / "rbi_chunks.sql"
CHECKPOINT_SCHEMA = "riq_graph"


def ensure_role(conn: psycopg.Connection, user: str, password: str) -> None:
    if user == conn.info.user:
        return  # a hosted database whose owner can't create roles runs the app as the owner
    exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (user,)).fetchone()
    verb = "ALTER" if exists else "CREATE"
    conn.execute(sql.SQL(verb + " ROLE {} WITH LOGIN PASSWORD {}").format(
        sql.Identifier(user), sql.Literal(password)))
    conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
        sql.Identifier(conn.info.dbname), sql.Identifier(user)))


def setup_checkpointer(admin_url: str) -> None:
    """LangGraph creates its tables in riq_graph (search_path), as the admin user."""
    from langgraph.checkpoint.postgres import PostgresSaver

    with psycopg.connect(admin_url, autocommit=True, prepare_threshold=0, row_factory=dict_row,
                         options=f"-c search_path={CHECKPOINT_SCHEMA}") as conn:
        PostgresSaver(conn).setup()


def migrate(admin_url: str) -> None:
    user, password = app_role()
    with psycopg.connect(admin_url, autocommit=True) as conn:
        ensure_role(conn, user, password)
        conn.execute(RBI_CHUNKS_SQL.read_text(encoding="utf-8"))
        migrations.apply(conn)  # changes to existing tables (sql/migrations/)
        conn.execute("CREATE SCHEMA IF NOT EXISTS riq_graph")
    setup_checkpointer(admin_url)
    with psycopg.connect(admin_url, autocommit=True) as conn:  # grants last: covers checkpoint tables
        conn.execute(SCHEMA_SQL.read_text(encoding="utf-8").replace("{app_role}", f'"{user}"'))


def main() -> None:
    load_repo_env()
    url = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("DATABASE_URL", "")
    if not url:
        raise SystemExit("DATABASE_URL is not set (see .env.example)")
    migrate(url)
    print(f"migrated: riq schema, riq_graph checkpoints, role {app_role()[0]!r}")


if __name__ == "__main__":
    main()
