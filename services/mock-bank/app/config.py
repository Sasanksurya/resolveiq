"""Service configuration, read from environment variables."""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv
from psycopg.conninfo import make_conninfo

DEFAULT_SCHEMA = "bank"
_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


@dataclass(frozen=True)
class Settings:
    database_url: str
    schema: str = DEFAULT_SCHEMA


@dataclass(frozen=True)
class ApiRole:
    """The read-only Postgres role the API logs in as (SELECT on the bank schema only)."""

    user: str
    password: str = field(repr=False)


def _load_repo_dotenv() -> None:
    """Load the repo-root .env when running locally; inside Docker there is none."""
    for parent in Path(__file__).resolve().parents:
        candidate = parent / ".env"
        if candidate.is_file():
            load_dotenv(candidate, override=False)
            return


def validate_schema(schema: str) -> str:
    """Schema names go into SET search_path, so allow only simple identifiers."""
    if not _SCHEMA_RE.match(schema):
        raise ValueError(f"invalid schema name: {schema!r}")
    return schema


def get_admin_database_url() -> str:
    """DATABASE_URL as given. Locally that is the admin user, used by seed.py and tests."""
    _load_repo_dotenv()
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is not set (see .env.example)")
    return database_url


def get_api_role() -> ApiRole:
    _load_repo_dotenv()
    user = os.environ.get("MOCK_BANK_DB_USER", "").strip()
    password = os.environ.get("MOCK_BANK_DB_PASSWORD", "")
    if not user or not password:
        raise RuntimeError("MOCK_BANK_DB_USER and MOCK_BANK_DB_PASSWORD must be set (see .env.example)")
    return ApiRole(user=validate_schema(user), password=password)  # same identifier rules


def api_database_url(database_url: str, role: ApiRole) -> str:
    """The same database, but logged in as the read-only API role."""
    return make_conninfo(database_url, user=role.user, password=role.password)


def get_settings() -> Settings:
    """API settings: always connects as the read-only role, never as the admin user."""
    _load_repo_dotenv()
    schema = validate_schema(os.environ.get("BANK_SCHEMA", DEFAULT_SCHEMA))
    return Settings(database_url=api_database_url(get_admin_database_url(), get_api_role()), schema=schema)


def get_test_contact() -> tuple[str, str]:
    """Email and phone of the one real test customer, from TEST_CUSTOMER_EMAIL / _PHONE."""
    _load_repo_dotenv()
    email = os.environ.get("TEST_CUSTOMER_EMAIL", "").strip()
    phone = os.environ.get("TEST_CUSTOMER_PHONE", "").strip()
    if not email or not phone:
        raise RuntimeError("TEST_CUSTOMER_EMAIL and TEST_CUSTOMER_PHONE must be set (see .env.example)")
    return email, phone
