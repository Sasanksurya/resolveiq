"""Which RBI paragraph applies to a fee or card case. Plain code: no search, no model.

For these three mistake types, applicability depends on facts code already has (when
the loan was sanctioned, what kind of account it is, whether the complaint is past
its resolution deadline), not on how the complaint is worded. So the clauses are
named here by id, the same way retrieve.py picks the Ombudsman scheme by the
complaint's received date.

Data limits: the mock bank has a loan `start_date` but no separate sanction date,
no MSME loan type and no BSBD account type. The start date stands in for the
sanction date. A BSBD account would need paragraphs 86 to 92 instead of 160.
"""

from __future__ import annotations

from datetime import date

from riq_pipeline.schemas import MistakeType

KFS_START = date(2024, 10, 1)  # para 348: term loans sanctioned on or after this day
RETAIL_TERM_LOANS = frozenset({"home", "personal", "vehicle"})

CARD_DUPLICATE_CLAUSES = ("RBC2025-63-2",)
# Cards para 85 gives compensation only where the grievance was also not redressed in time
CARD_OVERDUE_CLAUSES = ("CARDS2025-85",)
LOAN_KFS_CLAUSES = ("RBC2025-348-5",)
LOAN_DISCLOSURE_CLAUSES = ("RBC2025-327",)
MIN_BALANCE_SAVINGS_CLAUSES = ("RBC2025-160-4", "RBC2025-160-1", "RBC2025-160-2")
MIN_BALANCE_OTHER_CLAUSES = ("RBC2025-81-3", "RBC2025-81-7")  # para 160 covers savings accounts only


def kfs_applies(loan_type: str | None, sanctioned_on: date | None) -> bool:
    """True for a retail term loan sanctioned on or after 1 October 2024. Unknown = False."""
    return loan_type in RETAIL_TERM_LOANS and sanctioned_on is not None and sanctioned_on >= KFS_START


def clause_ids(mistake: MistakeType | None, *, loan_type: str | None = None,
               loan_sanctioned_on: date | None = None, account_type: str | None = None,
               resolution_overdue: bool = False) -> tuple[str, ...] | None:
    """The clauses a reply may rest on, or None if this mistake type is left to search.

    When a fact is unknown, the rule with the wider reach is used: paragraph 327
    (any loan) and paragraph 81 (any individual's service charge).
    """
    if mistake is MistakeType.CARD_DUPLICATE:
        return CARD_DUPLICATE_CLAUSES + (CARD_OVERDUE_CLAUSES if resolution_overdue else ())
    if mistake is MistakeType.LOAN_UNDISCLOSED_FEE:
        return LOAN_KFS_CLAUSES if kfs_applies(loan_type, loan_sanctioned_on) else LOAN_DISCLOSURE_CLAUSES
    if mistake is MistakeType.WRONG_MIN_BALANCE_CHARGE:
        return MIN_BALANCE_SAVINGS_CLAUSES if account_type == "savings" else MIN_BALANCE_OTHER_CLAUSES
    return None
