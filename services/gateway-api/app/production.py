"""Environment of the single hosted container (Dockerfile.render) and of seed_render.sh.

The host supplies DATABASE_URL, GROQ_API_KEY, BANK_API_KEY, JWT_SECRET and the logins.
Everything else is set here, and the safety settings are forced, not defaulted: a stray
SMTP password or NOTIFY_MODE=live in the environment cannot make a public demo send mail.

Passwords of the two restricted database roles, and the de-duplication hash key, are
derived from the database password, so the server and a seed run from a terminal agree
without any extra secret to copy around.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from collections.abc import MutableMapping

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

MOCK_BANK_PORT = 8001
APP_ROLE, BANK_ROLE = "riq_app", "riq_bank_api"

FORCED = {
    "APP_ENV": "production",
    "DEMO_MODE": "1",
    "NOTIFY_MODE": "console",
    "SHADOW_MODE": "0",
    "SMTP_USER": "", "SMTP_APP_PASSWORD": "", "SMTP_FROM": "",
    "WA_TOKEN": "", "WA_PHONE_NUMBER_ID": "",
    "TELEGRAM_BOT_TOKEN": "", "TELEGRAM_ALLOWED_CHAT_IDS": "",
    "ALLOWED_EMAILS": "", "ALLOWED_PHONES": "", "ALERT_EMAIL": "",
    "BANK_WEBHOOK_URL": "",
    "REDIS_URL": "",  # the pipeline runs in this process
    "LLM_PROVIDER": "groq",
    "OLLAMA_ENABLED": "0",
    "LANGFUSE_ENABLED": "0",
    "ML_BACKEND": "onnx",
    "BANK_SCHEMA": "bank",
    "MOCK_BANK_URL": f"http://127.0.0.1:{MOCK_BANK_PORT}",
    # The mock bank's "real" test customer: nothing is ever sent, so use placeholders.
    "TEST_CUSTOMER_EMAIL": "demo.customer@example.com",
    "TEST_CUSTOMER_PHONE": "+919000000000",
}
DEFAULTS = {
    "VERIFY_AS_OF_DATE": "2026-11-28",  # the simulated bank's "today"; its amounts are computed to it
    "DEMO_DAILY_CAP": "50",
    "ML_SERVICE_TIMEOUT_S": "60",
}


def can_create_roles(admin_url: str) -> bool:
    with psycopg.connect(admin_url) as conn:
        return conn.execute("SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user"
                            ).fetchone()[0]


def derive(secret: str, purpose: str) -> str:
    return hmac.new(secret.encode(), f"resolveiq:{purpose}".encode(), hashlib.sha256).hexdigest()


def apply(env: MutableMapping[str, str] | None = None, roles_allowed=can_create_roles) -> dict[str, str]:
    """Set the production environment in `env` (default os.environ) and return what was set.

    If the database user may not create roles, the app and the mock bank log in as that
    user instead (append-only audit is then enforced by the code only; a warning says so).
    """
    env = os.environ if env is None else env
    url = env.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    parts = conninfo_to_dict(url)
    owner, password = str(parts.get("user") or ""), str(parts.get("password") or "")
    if not owner or not password:
        raise RuntimeError("DATABASE_URL must include a user and a password")
    values = dict(FORCED)
    values |= {k: env.get(k, "").strip() or v for k, v in DEFAULTS.items()}
    values["DEDUP_HASH_KEY"] = derive(password, "dedup")
    if roles_allowed(url):
        app = (APP_ROLE, derive(password, APP_ROLE))
        bank = (BANK_ROLE, derive(password, BANK_ROLE))
    else:
        app = bank = (owner, password)
    values |= {"RIQ_APP_DB_USER": app[0], "RIQ_APP_DB_PASSWORD": app[1],
               "MOCK_BANK_DB_USER": bank[0], "MOCK_BANK_DB_PASSWORD": bank[1],
               "APP_DATABASE_URL": make_conninfo(url, user=app[0], password=app[1])}
    env.update(values)
    return values
