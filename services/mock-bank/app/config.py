"""Service configuration, read from environment variables."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

DEFAULT_SCHEMA = "bank"
_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


@dataclass(frozen=True)
class Settings:
    database_url: str
    schema: str = DEFAULT_SCHEMA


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


def get_settings() -> Settings:
    _load_repo_dotenv()
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is not set (see .env.example)")
    schema = validate_schema(os.environ.get("BANK_SCHEMA", DEFAULT_SCHEMA))
    return Settings(database_url=database_url, schema=schema)


def get_test_contact() -> tuple[str, str]:
    """Email and phone of the one real test customer, from TEST_CUSTOMER_EMAIL / _PHONE."""
    _load_repo_dotenv()
    email = os.environ.get("TEST_CUSTOMER_EMAIL", "").strip()
    phone = os.environ.get("TEST_CUSTOMER_PHONE", "").strip()
    if not email or not phone:
        raise RuntimeError("TEST_CUSTOMER_EMAIL and TEST_CUSTOMER_PHONE must be set (see .env.example)")
    return email, phone
