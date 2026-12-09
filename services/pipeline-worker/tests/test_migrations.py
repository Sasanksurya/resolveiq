"""The migrations on a real, throwaway database: an old table gains the new rules, once."""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest
from riq_pipeline import migrations
from riq_pipeline.config import load_env
from riq_pipeline.index_rbi import DDL

INSERT = ("INSERT INTO riq.rbi_chunks (id, rule, doc_title, para, url, text, verbatim, embedding, embed_model, "
          "content_hash) VALUES (%s, %s, 't', 'p', 'u', 'x', true, array_fill(0, ARRAY[384])::vector, 'm', 'h')")


@pytest.fixture
def throwaway_db():
    load_env()
    url = os.environ.get("DATABASE_URL", "")
    try:
        admin = psycopg.connect(url, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError:
        pytest.skip("no Postgres at DATABASE_URL")
    name = f"riq_migration_test_{uuid.uuid4().hex[:8]}"
    admin.execute(f"CREATE DATABASE {name}")
    try:
        with psycopg.connect(url, dbname=name, autocommit=True) as conn:
            yield conn
    finally:
        admin.execute(f"DROP DATABASE {name} WITH (FORCE)")
        admin.close()


@pytest.mark.integration
def test_migration_upgrades_an_existing_table_and_runs_once(throwaway_db) -> None:
    conn = throwaway_db
    conn.execute(DDL.read_text(encoding="utf-8"))  # the table as it was before this migration
    conn.execute(INSERT, ("old-row", "IOS_2021"))
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(INSERT, ("too-early", "IOS_2026"))
    assert migrations.apply(conn) == ["001_rbi_chunks_allow_ios_2026",
                                      "002_rbi_chunks_allow_rbc_cards_2025"]
    conn.execute(INSERT, ("new-row", "IOS_2026"))
    conn.execute(INSERT, ("rbc-row", "RBC_2025"))
    conn.execute(INSERT, ("cards-row", "CARDS_2025"))
    assert migrations.apply(conn) == []
    assert conn.execute("SELECT count(*) FROM riq.rbi_chunks").fetchone()[0] == 4
