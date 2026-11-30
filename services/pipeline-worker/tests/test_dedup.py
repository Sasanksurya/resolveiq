"""De-duplication: exact (customer + txn ref) and possible (time window + similarity)."""

from datetime import datetime, timedelta

import pytest
from riq_pipeline import signals
from riq_pipeline.dedup import CaseRef, cosine, find_duplicates
from riq_pipeline.money import IST
from riq_pipeline.redact import redact

from tests.fixtures import complaint

NOW = datetime(2026, 11, 28, 10, 0, tzinfo=IST)


def case(cid: str | None, customer: int = 201, refs=(), days_ago: float = 0, emb=None) -> CaseRef:
    return CaseRef(case_id=cid, customer_id=customer, txn_refs=list(refs),
                   created_at=NOW - timedelta(days=days_ago), embedding=emb)


def test_same_complaint_sent_twice_is_an_exact_duplicate() -> None:
    text = redact(complaint("upi_test_customer")["text"]).text
    refs = [r.value for r in signals.find_txn_refs(text)]
    first = case("RIQ-1", refs=refs, days_ago=0.01)
    r = find_duplicates(case(None, refs=refs), [first], 7, 0.85)
    assert r.status == "exact_duplicate" and r.duplicate_of == "RIQ-1"
    assert r.matches[0].shared_txn_refs == ["UPI684866618892"] and not r.provisional


def test_exact_match_ignores_case_and_any_age() -> None:
    r = find_duplicates(case(None, refs=["upi684866618892"]), [case("RIQ-1", refs=["UPI684866618892"],
                                                                     days_ago=90)], 7, 0.85)
    assert r.status == "exact_duplicate"


def test_other_customers_cases_never_match() -> None:
    r = find_duplicates(case(None, refs=["UPI1"], emb=[1, 0]),
                        [case("RIQ-9", customer=5, refs=["UPI1"], emb=[1, 0])], 7, 0.85)
    assert r.status == "unique"


def test_similar_complaint_in_the_window_is_a_provisional_possible_duplicate() -> None:
    r = find_duplicates(case(None, emb=[1.0, 0.1]), [case("RIQ-2", days_ago=3, emb=[1.0, 0.0])], 7, 0.85)
    assert r.status == "possible_duplicate" and r.provisional and r.duplicate_of == "RIQ-2"
    assert r.matches[0].similarity == pytest.approx(0.995, abs=0.001)


@pytest.mark.parametrize(("days_ago", "emb"), [(8, [1.0, 0.0]), (1, [0.0, 1.0])])
def test_outside_window_or_dissimilar_is_unique(days_ago: float, emb: list[float]) -> None:
    r = find_duplicates(case(None, emb=[1.0, 0.0]), [case("RIQ-3", days_ago=days_ago, emb=emb)], 7, 0.85)
    assert r.status == "unique" and r.matches == []


def test_exact_beats_possible_and_best_possible_comes_first() -> None:
    exact = find_duplicates(case(None, refs=["A"], emb=[1, 0]),
                            [case("RIQ-4", emb=[1, 0]), case("RIQ-5", refs=["A"])], 7, 0.85)
    assert exact.status == "exact_duplicate" and exact.duplicate_of == "RIQ-5"
    possible = find_duplicates(case(None, emb=[1, 0]),
                               [case("RIQ-6", emb=[0.9, 0.3]), case("RIQ-7", emb=[1, 0.05])], 7, 0.85)
    assert [m.case_id for m in possible.matches] == ["RIQ-7", "RIQ-6"]


def test_cosine() -> None:
    assert cosine([1, 0], [1, 0]) == 1.0 and cosine([1, 0], [0, 1]) == 0.0 and cosine([0, 0], [1, 1]) == 0.0
    with pytest.raises(ValueError):
        cosine([1], [1, 2])
