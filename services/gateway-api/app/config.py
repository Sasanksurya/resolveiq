"""Gateway settings, all from environment variables (see .env.example)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv
from psycopg.conninfo import make_conninfo

from app import demo

_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


def load_repo_env() -> None:
    for parent in Path(__file__).resolve().parents:
        if (parent / ".env").is_file():
            load_dotenv(parent / ".env", override=False)
            return


def identifier(value: str) -> str:
    if not _IDENT.match(value):
        raise ValueError(f"invalid SQL identifier: {value!r}")
    return value


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is not set (see .env.example)")
    return value


@dataclass(frozen=True)
class Account:
    username: str
    password_hash: str = field(repr=False)
    role: str


@dataclass(frozen=True)
class Settings:
    app_database_url: str = field(repr=False)  # logs in as the app role
    bank_api_key: str = field(repr=False)
    jwt_secret: str = field(repr=False)
    accounts: tuple[Account, ...]
    jwt_minutes: int = 60
    rate_complaints: str = "30/minute"
    rate_login: str = "5/minute"
    redis_url: str | None = field(default=None, repr=False)  # set: complaints go through the Redis queue
    demo_mode: bool = False  # public laptop demo: no /docs, made-up customer contacts (app/demo.py)
    demo_daily_cap: int = 0  # new cases + assistant questions per IST day; 0 = no cap


def app_role() -> tuple[str, str]:
    load_repo_env()
    return identifier(_required("RIQ_APP_DB_USER")), _required("RIQ_APP_DB_PASSWORD")


def app_database_url(admin_url: str) -> str:
    user, password = app_role()
    return make_conninfo(admin_url, user=user, password=password)


def database_url() -> str:
    """The app-role URL, for processes (the worker) that don't need the API's login settings."""
    load_repo_env()
    return os.environ.get("APP_DATABASE_URL") or app_database_url(_required("DATABASE_URL"))


def get_settings() -> Settings:
    load_repo_env()
    accounts = []
    for role in ("analyst", "manager"):
        user = os.environ.get(f"{role.upper()}_USERNAME", "").strip()
        hashed = os.environ.get(f"{role.upper()}_PASSWORD_HASH", "").strip()
        if user and hashed:
            if not hashed.startswith("$argon2"):
                raise RuntimeError(f"{role.upper()}_PASSWORD_HASH is not an argon2 hash. Make one with "
                                   "`uv run python -m app.hash_password` and wrap it in single quotes in .env")
            accounts.append(Account(user, hashed, role))
    if not accounts:
        raise RuntimeError("set ANALYST_USERNAME / ANALYST_PASSWORD_HASH (see .env.example)")
    secret = _required("JWT_SECRET")
    if len(secret) < 32:
        raise RuntimeError("JWT_SECRET must be at least 32 characters")
    url = os.environ.get("APP_DATABASE_URL") or app_database_url(_required("DATABASE_URL"))
    return Settings(
        app_database_url=url, bank_api_key=_required("BANK_API_KEY"), jwt_secret=secret,
        accounts=tuple(accounts), jwt_minutes=int(os.environ.get("JWT_MINUTES") or 60),
        rate_complaints=os.environ.get("RATE_LIMIT_COMPLAINTS") or "30/minute",
        rate_login=os.environ.get("RATE_LIMIT_LOGIN") or "5/minute",
        redis_url=os.environ.get("REDIS_URL", "").strip() or None,
        demo_mode=demo.demo_mode(), demo_daily_cap=demo.daily_cap(),
    )
