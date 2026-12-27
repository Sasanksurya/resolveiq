"""Two kinds of caller:
  * the bank's complaint system: an API key (X-API-Key), compared in constant time;
  * analysts and managers in the console: username + password (argon2 hash in env) -> JWT.
"""

from __future__ import annotations

import hmac
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings

ALGORITHM = "HS256"
ROLES = ("analyst", "manager")
_hasher = PasswordHasher()
# One argon2 verify takes 64 MB; one at a time, so parallel logins can't exhaust a small host.
_verify_lock = threading.Lock()
_DUMMY_HASH = _hasher.hash("timing-equaliser-not-a-real-password")
_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class User:
    username: str
    role: str


def settings_of(request: Request) -> Settings:
    return request.app.state.settings


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def authenticate(settings: Settings, username: str, password: str) -> User | None:
    # Bytes, because compare_digest refuses text with non-ASCII letters.
    account = next((a for a in settings.accounts if hmac.compare_digest(a.username.encode(), username.encode())), None)
    try:
        with _verify_lock:
            _hasher.verify(account.password_hash if account else _DUMMY_HASH, password)
    except (VerificationError, InvalidHashError):
        return None
    return User(account.username, account.role) if account else None


def issue_token(settings: Settings, user: User, now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    claims = {"sub": user.username, "role": user.role, "iat": now,
              "exp": now + timedelta(minutes=settings.jwt_minutes)}
    return jwt.encode(claims, settings.jwt_secret, algorithm=ALGORITHM)


def require_bank_client(request: Request, key: str | None = Depends(_api_key_header)) -> str:
    expected = settings_of(request).bank_api_key
    if not key or not hmac.compare_digest(key.encode(), expected.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or invalid API key")
    return "bank"


def require_user(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> User:
    if creds is None or creds.scheme.lower() != "bearer":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "login required",
                            headers={"WWW-Authenticate": "Bearer"})
    try:
        claims = jwt.decode(creds.credentials, settings_of(request).jwt_secret, algorithms=[ALGORITHM],
                            options={"require": ["exp", "sub", "role"]})
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or expired token",
                            headers={"WWW-Authenticate": "Bearer"}) from None
    if claims["role"] not in ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "role not allowed")
    return User(claims["sub"], claims["role"])
