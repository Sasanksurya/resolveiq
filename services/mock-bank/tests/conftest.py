"""Shared fixtures. API tests seed a throwaway schema "bank_test" and drop it afterwards,
so the real "bank" schema is never touched."""

from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

import seed
from app.config import Settings, get_settings
from app.main import create_app

TEST_SCHEMA = "bank_test"


@pytest.fixture(scope="session")
def data() -> seed.BankData:
    return seed.generate()


@pytest.fixture(scope="session")
def database_url() -> str:
    return get_settings().database_url


@pytest.fixture(scope="session")
def seeded_schema(database_url: str, data: seed.BankData) -> Iterator[str]:
    with psycopg.connect(database_url) as conn:
        seed.load(conn, data, TEST_SCHEMA)
    yield TEST_SCHEMA
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(TEST_SCHEMA)))


@pytest.fixture(scope="session")
def client(database_url: str, seeded_schema: str) -> Iterator[TestClient]:
    app = create_app(Settings(database_url=database_url, schema=seeded_schema))
    with TestClient(app) as c:
        yield c
