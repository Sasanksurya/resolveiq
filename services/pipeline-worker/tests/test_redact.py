"""Redaction: every PII type in the 20 fixtures goes; amounts, dates and refs stay."""

import pytest
from riq_pipeline import signals
from riq_pipeline.redact import PLACEHOLDER_RE, redact, verhoeff_valid

from tests.fixtures import complaint, complaints

IDS = [c["id"] for c in complaints()]


def test_fixture_set_has_20_complaints_covering_the_mix() -> None:
    cs = complaints()
    assert len(cs) == 20
    assert sum(c["lang"] == "hinglish" for c in cs) >= 4
    assert sum(c["injection"] for c in cs) == 1


@pytest.mark.parametrize("cid", IDS)
def test_every_pii_value_is_removed(cid: str) -> None:
    c = complaint(cid)
    out = redact(c["text"]).text
    leaked = [p for p in c["pii"] if p in out]
    assert not leaked, out


@pytest.mark.parametrize("cid", IDS)
def test_amounts_dates_and_refs_survive(cid: str) -> None:
    c = complaint(cid)
    out = redact(c["text"]).text
    assert [k for k in c["keep"] if k not in out] == [], out


@pytest.mark.parametrize("cid", IDS)
def test_keyword_hints_still_work_on_redacted_text(cid: str) -> None:
    """Over-redaction (e.g. Hinglish words taken for names) would break classification."""
    c = complaint(cid)
    hint = signals.india_hint(redact(c["text"]).text)
    assert hint.category == c["hint"]
    assert (hint.claimed_issue.value if hint.claimed_issue else None) == c["issue"]


def test_every_redacted_type_is_covered_by_fixtures() -> None:
    seen: set[str] = set()
    for c in complaints():
        seen |= set(redact(c["text"]).counts)
    assert seen == {"PERSON", "EMAIL", "CARD", "PAN", "AADHAAR", "UPI_ID", "IFSC", "PHONE", "ACCOUNT"}


def test_same_value_gets_same_placeholder_and_map_restores() -> None:
    text = "Call 9876543210. Again: 98765 43210. Email a.b@gmail.com"
    r = redact(text)
    assert r.text == "Call <PHONE_1>. Again: <PHONE_1>. Email <EMAIL_1>"
    assert r.mapping.restore("<EMAIL_1> / <PHONE_1>") == "a.b@gmail.com / 9876543210"


def test_redaction_map_never_shows_values_in_repr() -> None:
    r = redact("My PAN is ABCPK1234F")
    assert "ABCPK1234F" not in repr(r) and "ABCPK1234F" not in repr(r.mapping)
    assert "ABCPK1234F" not in r.text


def test_vpa_and_email_are_told_apart() -> None:
    r = redact("Paid ramesh72@oksbi, receipt to ramesh72@gmail.com")
    assert r.text == "Paid <UPI_ID_1>, receipt to <EMAIL_1>"


def test_long_number_is_an_account_only_with_account_context() -> None:
    assert redact("a/c no 123456789012").text == "a/c no <ACCOUNT_1>"
    assert redact("UTR 123456789012 failed").text == "UTR 123456789012 failed"


def test_aadhaar_needs_a_valid_check_digit() -> None:
    assert verhoeff_valid("860487647593") and not verhoeff_valid("860487647594")
    assert redact("number 8604 8764 7594").text == "number 8604 8764 7594"


def test_placeholders_are_recognisable() -> None:
    out = redact(complaint("upi_heavy_pii")["text"]).text
    assert set(PLACEHOLDER_RE.findall(out)) >= {"<PERSON_1>", "<ACCOUNT_1>", "<PAN_1>"}


def test_hinglish_words_are_not_taken_for_names() -> None:
    out = redact(complaint("upi_hinglish")["text"]).text
    assert "ko nahi mile" in out and "kab milega" in out and "Mera" in out
