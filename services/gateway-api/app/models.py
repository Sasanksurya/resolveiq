"""Request and response bodies."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from riq_pipeline.classify import Classification
from riq_pipeline.dedup import DedupResult
from riq_pipeline.draft import DraftResult
from riq_pipeline.retrieve import Retrieval
from riq_pipeline.schemas import VerifiedFacts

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
    mistake_type: str | None = None
    rbi_deadline: date | None = None  # RBI reversal deadline (T + TAT), from Verify; None if no TAT applies
    delay_days: int | None = None     # days past that deadline, from Verify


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
    # Typed with the pipeline's own models, so the OpenAPI schema (and the console's
    # generated TypeScript types) describe every field. Money stays a decimal string.
    classification: Classification | None
    dedup: DedupResult | None
    verified: VerifiedFacts | None
    retrieval: Retrieval | None
    draft: DraftResult | None
    final_reply: str | None
    decided_by: str | None
    decided_at: datetime | None
    audit: list[AuditEntry]


class DecisionOut(BaseModel):
    case_id: str
    status: Status


class StatusMessage(BaseModel):
    status: Literal["Registered", "In progress", "Resolved"]
    text: str
    at: datetime | None = None


class CaseStatus(BaseModel):
    """What a customer may see: no complaint text, amounts or reply body."""
    case_id: str
    status: Literal["Registered", "In progress", "Resolved"]
    filed_at: datetime
    updated_at: datetime
    messages: list[StatusMessage]
