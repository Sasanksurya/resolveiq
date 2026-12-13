"""The API's Postgres role can read the bank schema and nothing else.
In particular it has no access at all to the answer key in "<schema>_eval"."""

import psycopg
import pytest
import seed
from app.config import ApiRole
from fastapi.testclient import TestClient
from psycopg import sql


def _answer_key(schema: str) -> sql.Composed:
    return sql.SQL("{}.answer_key").format(sql.Identifier(seed.eval_schema_for(schema)))


def test_api_pool_logs_in_as_api_role(client: TestClient, api_role: ApiRole) -> None:
    with client.app.state.pool.connection() as conn:
        assert conn.execute("SELECT current_user").fetchone()["current_user"] == api_role.user


def test_api_role_cannot_read_answer_key(api_db_url: str, seeded_schema: str) -> None:
    with psycopg.connect(api_db_url) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(sql.SQL("SELECT count(*) FROM {}").format(_answer_key(seeded_schema)))


def test_api_pool_cannot_read_answer_key(client: TestClient, seeded_schema: str) -> None:
    with client.app.state.pool.connection() as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(sql.SQL("SELECT * FROM {} LIMIT 1").format(_answer_key(seeded_schema)))


def test_api_role_has_no_grants_on_eval_schema(database_url: str, seeded_schema: str, api_role: ApiRole) -> None:
    eval_schema = seed.eval_schema_for(seeded_schema)
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            sql.SQL(
                "SELECT has_schema_privilege(%(r)s, %(s)s, 'USAGE'), "
                "       has_table_privilege(%(r)s, %(t)s, 'SELECT'), "
                "       count(*) > 0 FROM {}"
            ).format(_answer_key(seeded_schema)),
            {"r": api_role.user, "s": eval_schema, "t": f"{eval_schema}.answer_key"},
        ).fetchone()
    assert row == (False, False, True)  # no access, though the admin sees rows


def test_api_role_can_read_bank_but_not_write(api_db_url: str, seeded_schema: str) -> None:
    with psycopg.connect(api_db_url) as conn:
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(seeded_schema)))
        assert conn.execute("SELECT count(*) FROM transactions").fetchone()[0] > 5_000
        # Even after turning off read-only sessions, the role has no write privileges.
        conn.execute("SET default_transaction_read_only = off")
        conn.commit()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE accounts SET balance = 0 WHERE id = 1")


def test_api_role_has_no_special_powers(database_url: str, seeded_schema: str, api_role: ApiRole) -> None:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            "SELECT rolsuper, rolcreaterole, rolcreatedb, rolbypassrls, rolreplication "
            "FROM pg_roles WHERE rolname = %s", (api_role.user,)
        ).fetchone()
    assert row == (False, False, False, False, False)


def test_a_createrole_user_who_is_not_superuser_can_run_it_twice(database_url: str) -> None:
    """A hosted database: the owner may create roles but is no superuser, and seeding may be
    repeated after an interrupted first start."""
    owner, role = "riq_test_owner", ApiRole(user="riq_test_api", password="not-a-secret")
    with psycopg.connect(database_url, autocommit=True) as conn:
        for name in (role.user, owner):
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(name)))
        conn.execute(sql.SQL("CREATE ROLE {} CREATEROLE").format(sql.Identifier(owner)))
        try:
            conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(owner)))
            seed.ensure_api_role(conn, role)
            seed.ensure_api_role(conn, role)  # the role exists now: must not restate SUPERUSER
        finally:
            conn.execute("RESET ROLE")
            for name in (role.user, owner):
                conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(name)))
