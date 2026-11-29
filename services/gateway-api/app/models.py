"""Request and response bodies."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Status = Literal["received", "processing", "awaiting_approval", "needs_human", "approved",
                 "edited_and_approved", "escalated"]


class ComplaintIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: int = Field(gt=0)
    text: str = Field(min_length=10, max_length=10_000)
    txn_ref: str | None = Field(default=None, max_length=40, pattern=r"^[A-Za-z0-9\-]+$")


class ComplaintAccepted(BaseModel):
    case_id: str
    status: Status
    duplicate_request: bool = False  # true when this Idempotency-Key was seen before


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class Token(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    role: str
    expires_in: int


class EditIn(BaseModel):
    body: str = Field(min_length=50, max_length=2500)


class EscalateIn(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class CaseSummary(BaseModel):
    case_id: str
    customer_id: int
    txn_ref: str | None
    status: Status
    rbi_category: str | None
    urgency: str | None
    needs_human_reasons: list[str]
    created_at: datetime
    updated_at: datetime


class AuditEntry(BaseModel):
    actor: str
    action: str
    before: Any | None
    after: Any | None
    at: datetime


class CaseDetail(CaseSummary):
    source_client: str
    redacted_text: str
    redaction_counts: dict[str, int]
    txn_refs: list[str]
    classification: dict | None
    dedup: dict | None
    verified: dict | None
    retrieval: dict | None
    draft: dict | None
    final_reply: str | None
    decided_by: str | None
    decided_at: datetime | None
    audit: list[AuditEntry]


class DecisionOut(BaseModel):
    case_id: str
    status: Status
