from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from riq_pipeline.dedup import CaseRef, find_duplicates
from riq_pipeline.dedup_facts import (
    DedupFacts,
    extract_amounts,
    extract_dates,
    extract_facts,
    extract_identifiers,
    facts_match,
    hash_id,
)

# ---------------------------------------------------------------- amounts


@pytest.mark.parametrize("text, expected", [
    ("Rs 12,000 was debited", ["12000.00"]),
    ("Rs. 2,500/- deducted", ["2500.00"]),
    ("₹8,221.95 debited", ["8221.95"]),
    ("INR 8221.95 ka payment", ["8221.95"]),
    ("7,400 rupees withdraw cheyyadaniki", ["7400.00"]),
    ("1,23,456.50 rupaye kat gaye", ["123456.50"]),          # Indian grouping, Hinglish
    ("charged 189 rs for nothing", ["189.00"]),
    ("a fee of $25.00", ["25.00"]),
    ("Rs 12,000 refund + Rs 700 compensation", ["12000.00", "700.00"]),
])
def test_amount_formats(text, expected) -> None:
    assert extract_amounts(text) == sorted(expected)


def test_plain_numbers_are_not_amounts() -> None:
    assert extract_amounts("ATM Ballia 9697, card ending 4321, LN20250100017") == []


# ---------------------------------------------------------------- dates


@pytest.mark.parametrize("text", [
    "on 2026-07-17", "on 17/07/2026", "on 17-07-2026", "on 17.07.2026", "on 17th July 2026",
    "on 17 Jul 2026", "on July 17, 2026", "17th of July 2026 ko", "17 July 2026 na",
])
def test_date_formats(text) -> None:
    assert extract_dates(text) == ["2026-07-17"]


def test_day_first_and_invalid_dates() -> None:
    assert extract_dates("on 03/07/2026") == ["2026-07-03"]      # Indian order: 3 July, not 7 March
    assert extract_dates("on 31/02/2026 or 2026-13-01") == []     # impossible dates are dropped
    assert extract_dates("last Tuesday, XX/XX/2026") == []        # relative and masked dates are ignored


# ---------------------------------------------------------------- identifiers


def ids(text: str) -> set[tuple[str, str]]:
    return set(extract_identifiers(text))


def test_upi_ids_but_not_email_addresses() -> None:
    assert ids("UPI to gayathri317@paytm failed") == {("upi", "gayathri317@paytm")}
    assert ids("mail me at priya.k@example.com") == set()


def test_loan_account_card_and_atm() -> None:
    assert ("loan", "LN20250100017") in ids("my loan LN20250100017 KFS")
    assert ("loan", "HL0012345") in ids("loan account no: HL0012345")
    assert ("account", "123456789012") in ids("account number 123456789012")
    assert ("card", "*4321") in ids("my debit card ending in 4321 was charged")
    assert ("atm", "ballia 9697") in ids("The ATM at Ballia 9697 did not give cash")
    assert ("atm", "ballia 9697") in ids("ATM Ballia 9697 lo cash raaledu")
    assert ("atm", "SBIN-00123") in ids("ATM ID: SBIN-00123 kept my money")


@pytest.mark.parametrize("text", [
    "Double charge on my debit card: Rs 9,807.57 at Issac, Dua and Prakash on 2026-07-17",
    "17th July 2026 ko Issac, Dua and Prakash pe card se ek hi baar payment kiya",
    "2026-07-17 na Issac, Dua and Prakash lo card tho okkasari pay chesanu",
    "I made one purchase at Issac, Dua and Prakash with my debit card",
])
def test_card_merchant_in_english_hinglish_and_telugu_english(text) -> None:
    assert ("merchant", "issac dua and prakash") in ids(text)


def test_merchant_needs_a_card_context() -> None:
    assert not any(k == "merchant" for k, _ in extract_identifiers("I was at Connaught Place on Monday."))


def test_identifiers_are_stored_hashed() -> None:
    facts = extract_facts("UPI to gayathri317@paytm, loan LN20250100017")
    assert all(":" in i and "gayathri" not in i and "LN2025" not in i for i in facts.ids)
    assert hash_id("upi", "a@ybl", key="k1") != hash_id("upi", "a@ybl", key="k2")   # keyed (HMAC)


# ---------------------------------------------------------------- matching rule

EN = "Amount ₹8,221.95 debited on 27 Oct 2026 for a UPI payment to gayathri317@paytm, not received."
HI = "2026-10-27 ko UPI payment kiya INR 8221.95 ka gayathri317@paytm ko, paise abhi tak nahi pahunche."


def test_retold_in_hinglish_matches_on_facts() -> None:
    assert facts_match(extract_facts(EN), extract_facts(HI))


def test_different_date_does_not_match() -> None:
    other_day = HI.replace("2026-10-27", "2026-10-28")
    assert not facts_match(extract_facts(EN), extract_facts(other_day))


def test_amount_and_identifier_are_enough_when_a_date_is_missing() -> None:
    no_date = "Still waiting for the Rs 8,221.95 I sent to gayathri317@paytm."
    assert facts_match(extract_facts(EN), extract_facts(no_date))


def test_amount_and_date_without_identifier_do_not_match() -> None:
    a = "Minimum balance charge of Rs 189 on 03/07/2026 is wrong."
    b = "On 03/07/2026 the bank charged me 189 rupees for minimum balance."
    assert not facts_match(extract_facts(a), extract_facts(b))


def test_same_identifier_other_amount_does_not_match() -> None:
    assert not facts_match(extract_facts(EN), extract_facts(EN.replace("8,221.95", "500")))
    assert not facts_match(None, extract_facts(EN))


# ---------------------------------------------------------------- find_duplicates (hybrid)

NOW = datetime(2026, 11, 1, 12, 0)


def ref(case_id, text, emb, days_ago=0) -> CaseRef:
    return CaseRef(case_id=case_id, customer_id=7, created_at=NOW - timedelta(days=days_ago),
                   embedding=emb, facts=extract_facts(text))


def test_hybrid_flags_on_facts_even_when_embeddings_disagree() -> None:
    r = find_duplicates(ref(None, HI, [0.0, 1.0]), [ref("RIQ-1", EN, [1.0, 0.0], days_ago=2)], 7, 0.81)
    assert r.status == "possible_duplicate" and r.matches[0].reason == "facts"
    assert r.matches[0].similarity == 0.0


def test_hybrid_reasons_and_order() -> None:
    new = ref(None, HI, [1.0, 0.0])
    earlier = [ref("RIQ-SIM", "something else entirely", [1.0, 0.01]), ref("RIQ-BOTH", EN, [1.0, 0.0])]
    r = find_duplicates(new, earlier, 7, 0.81)
    assert [(m.case_id, m.reason) for m in r.matches] == [("RIQ-BOTH", "both"), ("RIQ-SIM", "similarity")]


def test_facts_alone_work_without_embeddings_but_respect_the_window() -> None:
    assert find_duplicates(ref(None, HI, None), [ref("RIQ-1", EN, None, 3)], 7, 0.81).status == "possible_duplicate"
    assert find_duplicates(ref(None, HI, None), [ref("RIQ-1", EN, None, 30)], 7, 0.81).status == "unique"


def test_empty_facts_never_match() -> None:
    assert not facts_match(DedupFacts(), DedupFacts())
