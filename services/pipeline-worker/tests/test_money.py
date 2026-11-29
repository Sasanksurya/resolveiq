"""Money and date maths: deadlines, delay days, compensation, IST dates."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from riq_pipeline import money
from riq_pipeline.schemas import MistakeType

UPI = money.TAT_DAYS[MistakeType.UPI_FAILED_NO_CREDIT]
ATM = money.TAT_DAYS[MistakeType.ATM_NOT_DISPENSED]


def test_tat_table_matches_rbi_2019() -> None:
    assert (UPI, ATM) == (1, 5)
    for kind in (MistakeType.CARD_DUPLICATE, MistakeType.LOAN_UNDISCLOSED_FEE,
                 MistakeType.WRONG_MIN_BALANCE_CHARGE):
        assert money.TAT_DAYS[kind] is None


@pytest.mark.parametrize(("txn_date", "tat", "as_of", "expected_delay"), [
    (date(2026, 11, 20), 1, date(2026, 11, 20), 0),   # same day
    (date(2026, 11, 20), 1, date(2026, 11, 21), 0),   # deadline day itself is on time
    (date(2026, 11, 20), 1, date(2026, 11, 22), 1),   # one day late
    (date(2026, 11, 1), 5, date(2026, 11, 6), 0),     # ATM deadline day
    (date(2026, 11, 1), 5, date(2026, 11, 7), 1),     # ATM one day late
    (date(2026, 11, 20), 1, date(2026, 11, 10), 0),   # as-of before the txn never goes negative
])
def test_delay_days_edges(txn_date: date, tat: int, as_of: date, expected_delay: int) -> None:
    assert money.delay_days(txn_date, tat, as_of) == expected_delay


@pytest.mark.parametrize(("txn_date", "tat", "expected_deadline"), [
    (date(2026, 1, 31), 1, date(2026, 2, 1)),     # month end
    (date(2026, 4, 30), 1, date(2026, 5, 1)),     # 30-day month end
    (date(2026, 12, 31), 1, date(2027, 1, 1)),    # year end
    (date(2026, 12, 28), 5, date(2027, 1, 2)),    # ATM across the year end
    (date(2027, 2, 28), 1, date(2027, 3, 1)),     # non-leap February
    (date(2028, 2, 28), 1, date(2028, 2, 29)),    # leap day
    (date(2028, 2, 26), 5, date(2028, 3, 2)),     # ATM across a leap February
])
def test_deadline_across_month_and_year_ends(txn_date: date, tat: int, expected_deadline: date) -> None:
    assert money.deadline(txn_date, tat) == expected_deadline


def test_delay_across_year_end() -> None:
    # UPI on 31 Dec, due 1 Jan; on 5 Jan it is 4 days late.
    assert money.delay_days(date(2026, 12, 31), 1, date(2027, 1, 5)) == 4
    assert money.compensation(date(2026, 12, 31), 1, date(2027, 1, 5)) == Decimal("400.00")


def test_test_customer_upi_case() -> None:
    # Rs 12,000 UPI on 20 Nov 2026, still pending on 28 Nov: due 21 Nov, 7 days late.
    t, as_of = date(2026, 11, 20), date(2026, 11, 28)
    assert money.deadline(t, UPI) == date(2026, 11, 21)
    assert money.delay_days(t, UPI, as_of) == 7
    assert money.compensation(t, UPI, as_of) == Decimal("700.00")
    assert money.refund(Decimal("12000")) == Decimal("12000.00")


def test_compensation_is_zero_without_tat() -> None:
    assert money.compensation(date(2026, 1, 1), None, date(2026, 11, 28)) == Decimal("0.00")


def test_compensation_is_exact_decimal() -> None:
    value = money.compensation(date(2026, 10, 1), ATM, date(2026, 11, 28))  # 58 days - 5 = 53
    assert isinstance(value, Decimal)
    assert str(value) == "5300.00"


def test_to_money_refuses_float_and_rounds_half_up() -> None:
    with pytest.raises(TypeError):
        money.to_money(0.1)  # type: ignore[arg-type]
    assert money.to_money("10.005") == Decimal("10.01")
    assert money.to_money(5) == Decimal("5.00")


def test_refund_must_be_positive() -> None:
    with pytest.raises(ValueError):
        money.refund(Decimal("0"))


def test_txn_date_uses_ist_not_utc() -> None:
    # 20:00 UTC on 19 Nov is 01:30 IST on 20 Nov.
    assert money.txn_date_ist(datetime(2026, 11, 19, 20, 0, tzinfo=timezone.utc)) == date(2026, 11, 20)
    # 23:59 IST stays on the same IST day.
    assert money.txn_date_ist(datetime(2026, 11, 20, 23, 59, tzinfo=money.IST)) == date(2026, 11, 20)


def test_txn_date_refuses_naive_datetime() -> None:
    with pytest.raises(ValueError):
        money.txn_date_ist(datetime(2026, 11, 20, 12, 0))


def test_as_of_date_uses_env_when_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIFY_AS_OF_DATE", "2026-11-28")
    assert money.as_of_date() == date(2026, 11, 28)


def test_as_of_date_falls_back_to_today_in_ist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(money, "load_env", lambda: None)  # ignore any value in the local .env
    monkeypatch.delenv("VERIFY_AS_OF_DATE", raising=False)
    # 20:00 UTC on 28 Nov is already 29 Nov in India.
    now = datetime(2026, 11, 28, 20, 0, tzinfo=timezone.utc)
    assert money.as_of_date(now) == date(2026, 11, 29)
    assert money.today_ist(now - timedelta(hours=2)) == date(2026, 11, 28)  # 23:30 IST


def test_credit_by_is_as_of_plus_configured_days(monkeypatch: pytest.MonkeyPatch) -> None:
    assert money.credit_by(date(2026, 11, 28), 1) == date(2026, 11, 29)
    assert money.credit_by(date(2026, 12, 31), 1) == date(2027, 1, 1)
    monkeypatch.setattr(money, "load_env", lambda: None)
    monkeypatch.setenv("REFUND_CREDIT_DAYS", "3")
    assert money.credit_by(date(2026, 11, 28)) == date(2026, 12, 1)
    with pytest.raises(ValueError):
        money.credit_by(date(2026, 11, 28), -1)
