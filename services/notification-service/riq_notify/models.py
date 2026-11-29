"""What gets sent, and what happened when we tried."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Channel = Literal["email", "telegram"]
Status = Literal["sent", "logged", "blocked", "failed"]


class Notification(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    case_id: str = Field(min_length=1, max_length=40)
    channel: Channel
    to: str = Field(min_length=1, max_length=320)      # email address or Telegram chat id
    subject: str = Field(default="", max_length=200)   # email only
    body: str = Field(min_length=1, max_length=4000)   # Telegram's limit is 4096 characters


class Delivery(BaseModel):
    """Outcome of one send. `detail` never contains credentials."""

    status: Status
    channel: Channel
    to: str                      # masked, safe to log
    sender: str
    attempts: int = 1
    detail: str = ""
    provider_id: str | None = None


def mask(address: str) -> str:
    """'priya.k@example.com' -> 'pr***@example.com'; '123456789' -> '***6789'."""
    if "@" in address:
        user, _, domain = address.partition("@")
        return f"{user[:2]}***@{domain}"
    return f"***{address[-4:]}" if len(address) > 4 else "***"
