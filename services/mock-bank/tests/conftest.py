"""Shared fixtures. API tests seed throwaway schemas "bank_test" and "bank_test_eval"
and drop them afterwards, so the real "bank" / "bank_eval" schemas are never touched.
Seeding uses the admin DATABASE_URL; the API under test logs in as the read-only role."""

from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

import plant
import seed
from app.config import ApiRole, Settings, api_database_url, get_admin_database_url, get_api_role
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
    """Admin connection, used only to seed and inspect."""
    return get_admin_database_url()


@pytest.fixture(scope="session")
def api_role() -> ApiRole:
    return get_api_role()


@pytest.fixture(scope="session")
def api_db_url(database_url: str, api_role: ApiRole) -> str:
    """The connection the API itself uses: the read-only role."""
    return api_database_url(database_url, api_role)


@pytest.fixture(scope="session")
def seeded_schema(database_url: str, api_role: ApiRole, planted: plant.Planted) -> Iterator[str]:
    with psycopg.connect(database_url) as conn:
        seed.ensure_api_role(conn, api_role)
        seed.load(conn, planted.data, TEST_SCHEMA, planted.answer_key, api_role=api_role.user)
    yield TEST_SCHEMA
    with psycopg.connect(database_url, autocommit=True) as conn:
        for schema in (TEST_SCHEMA, seed.eval_schema_for(TEST_SCHEMA)):
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture(scope="session")
def client(api_db_url: str, seeded_schema: str) -> Iterator[TestClient]:
    app = create_app(Settings(database_url=api_db_url, schema=seeded_schema))
    with TestClient(app) as c:
        yield c
