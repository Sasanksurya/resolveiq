"""The RIQ-10002 demo seed: id planning, the checks before and after approval, and the create flow."""

from __future__ import annotations

import copy
from decimal import Decimal

import pytest
from app import seed_demo as sd

ANALYST = "asha"


def good_case(status: str = "awaiting_approval") -> dict:
    case = {
        "case_id": sd.CASE_ID, "status": status, "customer_id": 33, "txn_ref": "UPI196001338908",
        "rbi_category": "DIGITAL_BANKING", "needs_human_reasons": [], "final_reply": None, "decided_by": None,
        "verified": {"mistake_type": "UPI_FAILED_NO_CREDIT", "txn_date": "2026-11-20", "as_of_date": "2026-11-28",
                     "delay_days": 7, "refund": "16949.82", "compensation": "700.00"},
        "draft": {"draft": {"citations": ["TAT2019-UPI-4A", "IOS2021-ESCALATION"], "body": "..."}},
        "audit": [{"action": a} for a in sd.AUDIT_STEPS[:-1]],
    }
    if status == "approved":
        case.update(final_reply="Dear Customer ...", decided_by=ANALYST)
        case["audit"].append({"action": "approved"})
    return case


GOOD_KEY = {"category": "UPI_FAILED_NO_CREDIT", "txn_date": "2026-11-20", "delay_days": 7,
            "refund_amount": Decimal("16949.82"), "compensation_amount": Decimal("700.00")}


# ---------- case id ----------


@pytest.mark.parametrize(("last", "called", "want"), [(10001, False, 10001), (10001, True, 10002),
                                                       (10004, True, 10005)])
def test_next_case_number(last, called, want) -> None:
    assert sd.next_case_number(last, called) == want


def test_sequence_target() -> None:
    assert sd.sequence_target(10001) == 10001  # fresh DB: skip RIQ-10001
    assert sd.sequence_target(10002) is None
    with pytest.raises(sd.SeedError, match="already passed"):
        sd.sequence_target(10003)


# ---------- checks ----------


def test_expected_case_has_no_problems() -> None:
    assert sd.problems_before_approval(good_case()) == []
    assert sd.problems_after_approval(good_case("approved"), ANALYST) == []


def test_wrong_compensation_is_not_approved() -> None:
    case = good_case()
    case["verified"].update(delay_days=16, compensation="1600.00", as_of_date="2026-12-07")  # as-of not pinned
    found = sd.problems_before_approval(case)
    assert any("compensation" in p for p in found) and any("as_of_date" in p for p in found)


def test_needs_human_or_missing_clause_is_not_approved() -> None:
    case = good_case("needs_human")
    case["draft"] = None
    found = sd.problems_before_approval(case)
    assert any("status" in p for p in found) and any("TAT2019-UPI-4A" in p for p in found)


def test_after_approval_checks_decider_and_audit() -> None:
    case = good_case("approved")
    case["decided_by"] = "someone-else"
    case["audit"] = case["audit"][2:]
    found = sd.problems_after_approval(case, ANALYST)
    assert any("decided_by" in p for p in found) and any("received" in p for p in found)


def test_answer_key_must_match_the_demo() -> None:
    sd.check_answer_key(GOOD_KEY)
    with pytest.raises(sd.SeedError, match="seed.py"):
        sd.check_answer_key(None)
    with pytest.raises(sd.SeedError, match="expects"):
        sd.check_answer_key({**GOOD_KEY, "refund_amount": Decimal("16949.00")})


# ---------- create flow ----------


class FakeApi:
    def __init__(self, settled: dict, case_id: str = sd.CASE_ID) -> None:
        self.settled, self.case_id = settled, case_id
        self.filed, self.approved = 0, 0

    def file(self, demo) -> str:
        self.filed += 1
        return self.case_id

    def case(self, case_id: str) -> dict:
        if self.approved:
            return good_case("approved")
        return copy.deepcopy(self.settled)

    def approve(self, case_id: str) -> int:
        self.approved += 1
        return 200


class FakeDb:
    def __init__(self, key: dict | None = GOOD_KEY) -> None:
        self.key, self.pointed = key, 0

    def answer_key(self, txn_ref: str):
        return self.key

    def point_sequence_at_demo_case(self) -> None:
        self.pointed += 1


@pytest.fixture
def pinned(monkeypatch):
    monkeypatch.setenv("VERIFY_AS_OF_DATE", sd.AS_OF_DATE)


def test_create_files_checks_and_approves(pinned) -> None:
    api, db = FakeApi(good_case()), FakeDb()
    case = sd.create(api, db, ANALYST, timeout_s=1)
    assert (api.filed, api.approved, db.pointed) == (1, 1, 1)
    assert sd.problems_after_approval(case, ANALYST) == []


def test_create_never_approves_a_different_case(pinned) -> None:
    bad = good_case()
    bad["verified"]["refund"] = "99999.00"
    api = FakeApi(bad)
    with pytest.raises(sd.SeedError, match="not approved"):
        sd.create(api, FakeDb(), ANALYST, timeout_s=1)
    assert api.approved == 0


def test_create_stops_if_the_id_is_not_riq_10002(pinned) -> None:
    api = FakeApi(good_case(), case_id="RIQ-10003")
    with pytest.raises(sd.SeedError, match="RIQ-10003"):
        sd.create(api, FakeDb(), ANALYST, timeout_s=1)
    assert api.approved == 0


def test_create_needs_the_pinned_as_of_date(monkeypatch) -> None:
    monkeypatch.setenv("VERIFY_AS_OF_DATE", "")
    api = FakeApi(good_case())
    with pytest.raises(sd.SeedError, match="VERIFY_AS_OF_DATE"):
        sd.create(api, FakeDb(), ANALYST, timeout_s=1)
    assert api.filed == 0


# ---------- the sequence on real Postgres ----------


def test_point_sequence_on_a_fresh_database(db, test_db) -> None:
    seed_db = sd.Database(test_db)
    try:
        db.execute("ALTER SEQUENCE riq.case_seq RESTART WITH 10001")
        seed_db.point_sequence_at_demo_case()
        seed_db.point_sequence_at_demo_case()  # running it twice changes nothing
        assert db.execute("SELECT nextval('riq.case_seq')").fetchone()[0] == 10002
        with pytest.raises(sd.SeedError, match="already passed"):
            seed_db.point_sequence_at_demo_case()  # next would now be 10003
        assert not seed_db.case_exists() and seed_db.fingerprint() is None
    finally:
        db.execute("ALTER SEQUENCE riq.case_seq RESTART WITH 10001")
