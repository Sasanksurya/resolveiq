from __future__ import annotations

import random
from collections import Counter
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError
from riq_eval import build_golden as bg
from riq_eval import templates as T
from riq_eval.golden_schema import Expected, GoldenCase

# ---------------------------------------------------------------- schema rules


def _fault(**over) -> dict:
    base = dict(status="awaiting_approval", rbi_category="DIGITAL_BANKING", bank_at_fault=True, verified=True,
                mistake_type="UPI_FAILED_NO_CREDIT", txn_ref="UPI1", refund=Decimal("10.00"),
                compensation=Decimal("0.00"), delay_days=0)
    return base | over


def test_bank_fault_case_must_carry_the_amounts() -> None:
    Expected(**_fault())
    with pytest.raises(ValidationError, match="refund"):
        Expected(**_fault(refund=None))


def test_duplicate_must_name_the_original_and_needs_human_a_reason() -> None:
    with pytest.raises(ValidationError, match="duplicate_of"):
        Expected(status=None, rbi_category=None, bank_at_fault=None, verified=None, dedup="possible_duplicate")
    with pytest.raises(ValidationError, match="needs_human_reason"):
        Expected(status="needs_human", rbi_category=None, bank_at_fault=None, verified=None)


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        Expected(**_fault(), surprise=1)


# ---------------------------------------------------------------- formatting


@pytest.mark.parametrize("value, want", [("12000", "12,000"), ("123456.78", "1,23,456.78"), ("999", "999"),
                                         ("1000.50", "1,000.50"), ("12345678", "1,23,45,678")])
def test_indian_digit_grouping(value: str, want: str) -> None:
    assert T.indian_group(Decimal(value)) == want


def test_amount_and_date_formats_keep_the_true_value() -> None:
    rng = random.Random(0)
    for _ in range(50):
        text = T.format_amount(Decimal("12000.00"), rng)
        assert "12,000" in text or "12000" in text
        assert "2026" in T.format_date(date(2026, 11, 20), rng) or "20" in T.format_date(date(2026, 11, 20), rng)


def test_every_mistake_type_has_templates_in_every_language() -> None:
    for bank in (T.MISTAKE_EN, T.MISTAKE_HI_EN, T.MISTAKE_TE_EN):
        assert set(bank) == set(bg.CATEGORY)
    assert set(T.RETOLD) == set(bg.CATEGORY)


def test_fake_aadhaar_numbers_pass_the_checksum_the_redactor_uses() -> None:
    from riq_pipeline.redact import verhoeff_valid

    rng = random.Random(1)
    for _ in range(200):
        number = bg.fake_aadhaar(rng)
        assert len(number) == 14 and number[0] in "23456789"
        assert verhoeff_valid(number.replace(" ", ""))


# ---------------------------------------------------------------- the committed file


@pytest.fixture(scope="module")
def golden() -> list[GoldenCase]:
    return bg.read_golden()


def test_golden_file_has_the_planned_mix(golden) -> None:
    assert len(golden) == 300
    assert [c.id for c in golden] == [f"G{i:03d}" for i in range(1, 301)]
    assert Counter(c.group for c in golden) == {
        "bank_mistake": 138, "regional_language": 30, "heavy_pii": 20, "not_bank_fault": 32,
        "duplicate": 30, "vague": 30, "injection": 20}
    assert sum(c.llm_subset for c in golden) == 30


def test_every_planted_mistake_names_the_clause_it_should_cite(golden) -> None:
    originals = [c for c in golden if c.expected.bank_at_fault]
    assert len(originals) == 188 and all(c.expected.clause_id for c in originals)
    for c in originals:
        e = c.expected
        if e.mistake_type == "LOAN_UNDISCLOSED_FEE":
            new = e.loan_sanctioned_on >= bg.KFS_LOANS_FROM
            assert e.clause_id == ("RBC2025-348-5" if new else "RBC2025-327"), c.id
        elif e.mistake_type == "WRONG_MIN_BALANCE_CHARGE":
            assert e.clause_id == ("RBC2025-160-1" if e.account_type == "savings" else "RBC2025-81-3"), c.id
        elif e.mistake_type == "CARD_DUPLICATE":
            assert e.clause_id == "RBC2025-63-2", c.id


def test_cases_are_in_filing_order_and_duplicates_come_later(golden) -> None:
    times = [c.filed_at for c in golden]
    assert times == sorted(times)
    by_id = {c.id: c for c in golden}
    for c in golden:
        if c.expected.duplicate_of:
            assert by_id[c.expected.duplicate_of].filed_at < c.filed_at


def test_the_stage4_test_customer_case_is_first_and_in_the_llm_subset(golden) -> None:
    first = golden[0]
    assert first.txn_ref == bg.TEST_CUSTOMER_TXN and first.llm_subset
    assert first.expected.refund == Decimal("12000.00")


def test_pii_values_appear_in_the_text_and_no_real_looking_email_domains(golden) -> None:
    for c in golden:
        for value in c.expected.pii_values:
            assert value in c.text, (c.id, value)
        if c.group == "heavy_pii":
            emails = [v for v in c.expected.pii_values if "@" in v and "." in v.split("@")[1]]
            assert emails and all(e.endswith("@example.com") for e in emails), c.id


# ---------------------------------------------------------------- against the seeded bank


@pytest.fixture(scope="module")
def snapshot():
    try:
        return bg.load_snapshot()
    except Exception as exc:  # no db running, or not seeded
        pytest.skip(f"seeded mock bank not reachable: {exc}")


@pytest.mark.integration
def test_build_is_deterministic_and_matches_the_committed_file(snapshot, golden) -> None:
    first, second = bg.Builder(snapshot).build(), bg.Builder(snapshot).build()
    assert first == second
    assert [c.model_dump() for c in first] == [c.model_dump() for c in golden]


@pytest.mark.integration
def test_check_passes_and_catches_a_wrong_amount(snapshot, golden) -> None:
    assert bg.check(golden, snapshot) == []
    i = next(i for i, c in enumerate(golden) if c.expected.bank_at_fault)
    bad_expected = golden[i].expected.model_copy(update={"compensation": golden[i].expected.compensation + 100})
    tampered = list(golden)
    tampered[i] = golden[i].model_copy(update={"expected": bad_expected})
    problems = bg.check(tampered, snapshot)
    assert len(problems) == 1 and "answer key says" in problems[0]


@pytest.mark.integration
def test_check_catches_a_duplicate_pointing_at_a_later_case(snapshot, golden) -> None:
    i = next(i for i, c in enumerate(golden) if c.expected.duplicate_of)
    late = golden[i].model_copy(update={"filed_at": datetime(2020, 1, 1, tzinfo=UTC)})
    tampered = list(golden)
    tampered[i] = late
    assert any("not an earlier case" in p for p in bg.check(tampered, snapshot))
