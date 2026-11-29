"""Shared fixtures. API tests seed throwaway schemas "bank_test" and "bank_test_eval"
and drop them afterwards, so the real "bank" / "bank_eval" schemas are never touched."""

from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

import plant
import seed
from app.config import Settings, get_settings
from app.main import create_app

TEST_SCHEMA = "bank_test"
# Fake contact for tests: the real TEST_CUSTOMER_* values are never needed here.
FAKE_CONTACT = plant.ContactDetails(email="test.customer@example.org", phone="+919000000001")


@pytest.fixture(scope="session")
def data() -> seed.BankData:
    return seed.generate()


@pytest.fixture(scope="session")
def planted(data: seed.BankData) -> plant.Planted:
    return plant.plant(data, FAKE_CONTACT)


@pytest.fixture(scope="session")
def seeded_data(planted: plant.Planted) -> seed.BankData:
    """What the test schema actually holds: base rows plus planted mistakes."""
    return planted.data


@pytest.fixture(scope="session")
def database_url() -> str:
    return get_settings().database_url


@pytest.fixture(scope="session")
def seeded_schema(database_url: str, planted: plant.Planted) -> Iterator[str]:
    with psycopg.connect(database_url) as conn:
        seed.load(conn, planted.data, TEST_SCHEMA, planted.answer_key)
    yield TEST_SCHEMA
    with psycopg.connect(database_url, autocommit=True) as conn:
        for schema in (TEST_SCHEMA, seed.eval_schema_for(TEST_SCHEMA)):
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture(scope="session")
def client(database_url: str, seeded_schema: str) -> Iterator[TestClient]:
    app = create_app(Settings(database_url=database_url, schema=seeded_schema))
    with TestClient(app) as c:
        yield c
