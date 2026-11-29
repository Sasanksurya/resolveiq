"""Read-only Postgres connection pool for the mock bank API."""

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import validate_schema


def make_pool(database_url: str, schema: str) -> ConnectionPool:
    """Pool whose connections are read-only and scoped to `schema`.

    Read-only is enforced by Postgres itself (default_transaction_read_only),
    so even a buggy query cannot write.
    """
    ident = sql.Identifier(validate_schema(schema))

    def configure(conn: psycopg.Connection) -> None:
        conn.autocommit = True
        conn.execute("SET default_transaction_read_only = on")
        conn.execute(sql.SQL("SET search_path TO {}").format(ident))
        conn.execute("SET TimeZone = 'Asia/Kolkata'")  # timestamps returned in IST
        conn.autocommit = False
        conn.read_only = True

    return ConnectionPool(
        database_url,
        min_size=1,
        max_size=5,
        open=False,
        configure=configure,
        kwargs={"row_factory": dict_row},
    )
