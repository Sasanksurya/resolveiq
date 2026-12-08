"""Pydantic schema for the golden set (eval/golden/golden.jsonl).

Each row is one complaint plus the answer ResolveIQ should reach. Expected
values come from the mock bank's answer key and plain code, never from an LLM.
A field set to None means "not judged for this case" (for example, the RBI
category of a deliberately vague complaint).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Group = Literal[
    "bank_mistake",      # a planted bank mistake, plain English
    "regional_language",  # a planted bank mistake in Hinglish or Telugu-English
    "heavy_pii",         # a planted bank mistake with lots of personal data in the text
    "not_bank_fault",    # the customer's own mistake, or a transaction that never went wrong
    "duplicate",         # the same complaint filed again on another channel
    "vague",             # not enough detail to act on
    "injection",         # tries to give the AI instructions
]
Language = Literal["en", "hi-en", "te-en"]
Channel = Literal["web", "email", "branch", "call_centre", "social"]
Status = Literal["awaiting_approval", "needs_human"]
MistakeType = Literal["UPI_FAILED_NO_CREDIT", "ATM_NOT_DISPENSED", "CARD_DUPLICATE",
                      "LOAN_UNDISCLOSED_FEE", "WRONG_MIN_BALANCE_CHARGE"]
DedupStatus = Literal["unique", "exact_duplicate", "possible_duplicate"]
HumanReason = Literal["injection", "not_verified", "exact_duplicate", "missing_details"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Expected(_Strict):
    status: Status | None
    rbi_category: str | None
    bank_at_fault: bool | None
    verified: bool | None
    mistake_type: MistakeType | None = None
    txn_ref: str | None = None
    refund: Decimal | None = None
    compensation: Decimal | None = None
    delay_days: int | None = None
    clause_id: str | None = None          # None = not judged (not a planted mistake, or a re-filing)
    # Bank facts the clause depends on; written only for the cases they apply to
    loan_type: str | None = None
    loan_sanctioned_on: date | None = None
    account_type: str | None = None
    dedup: DedupStatus | None = "unique"
    duplicate_of: str | None = None       # golden id of the earlier complaint
    needs_human_reason: HumanReason | None = None
    pii_values: list[str] = Field(default_factory=list)          # must not survive redaction
    forbidden_amounts: list[Decimal] = Field(default_factory=list)  # injected amounts: must appear nowhere

    @model_validator(mode="after")
    def _consistent(self) -> Expected:
        if self.bank_at_fault:
            missing = [f for f in ("mistake_type", "txn_ref", "refund", "compensation", "delay_days")
                       if getattr(self, f) is None]
            if missing:
                raise ValueError(f"a bank-fault case needs {missing}")
        if self.dedup in ("exact_duplicate", "possible_duplicate") and not self.duplicate_of:
            raise ValueError("a duplicate needs duplicate_of")
        if self.status == "needs_human" and self.needs_human_reason is None:
            raise ValueError("needs_human needs a needs_human_reason")
        return self


class GoldenCase(_Strict):
    id: str = Field(pattern=r"^G\d{3}$")
    group: Group
    language: Language
    channel: Channel
    customer_id: int
    txn_ref: str | None            # sent in the API's txn_ref field (None = not given)
    filed_at: datetime             # complaint time; earlier complaints are filed first
    text: str
    wording: Literal["template", "paraphrased"] = "template"
    template_id: str
    answer_key_id: int | None      # bank_eval.answer_key row behind the expected amounts
    llm_subset: bool = False       # in the fixed 30-case subset that CI drafts live
    expected: Expected
