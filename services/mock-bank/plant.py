"""Plant known mistakes into the seeded bank data and build their answer key.

Five mistake types, 30-50 of each, plus one real test customer (from
TEST_CUSTOMER_EMAIL / TEST_CUSTOMER_PHONE) with a failed Rs 12,000 UPI payment
whose refund is pending. Each planted transaction gets one answer-key row with
the correct category and the exact refund and compensation owed.

Compensation (RBI circular on harmonised TAT, Sept 2019, calendar days, T = txn date):
  * failed UPI, account debited but beneficiary not credited: reverse by T+1
  * ATM, account debited but cash not dispensed: reverse by T+5
  * after the deadline: Rs 100 for every day of delay
Refunds are still pending, so the delay runs up to the fixed AS_OF_DATE (never
"today"), which keeps the answer key deterministic. Pending UPI/ATM cases are
dated within the PENDING_WINDOW_DAYS before AS_OF_DATE, as a real complaint
would be, so delays stay at most about 60 days.

Planting uses its own Random(42) and Faker(42), so the base rows from
seed.generate() are left exactly as they were; planted rows are appended.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from faker import Faker

import seed
from seed import IST, WINDOW_END, WINDOW_START, Account, BankData, Customer, Transaction

AS_OF_DATE = date(2026, 11, 28)
COMPENSATION_PER_DAY = Decimal("100.00")
UPI_TAT_DAYS = 1
ATM_TAT_DAYS = 5
PENDING_WINDOW_DAYS = 60  # pending refunds are at most this old on AS_OF_DATE
PLANT_MIN, PLANT_MAX = 30, 50

UPI_FAILED = "UPI_FAILED_NO_CREDIT"
ATM_NOT_DISPENSED = "ATM_NOT_DISPENSED"
CARD_DUPLICATE = "CARD_DUPLICATE"
LOAN_UNDISCLOSED_FEE = "LOAN_UNDISCLOSED_FEE"
WRONG_MIN_BALANCE = "WRONG_MIN_BALANCE_CHARGE"
CATEGORIES = (UPI_FAILED, ATM_NOT_DISPENSED, CARD_DUPLICATE, LOAN_UNDISCLOSED_FEE, WRONG_MIN_BALANCE)

TAT_DAYS: dict[str, int | None] = {
    UPI_FAILED: UPI_TAT_DAYS,
    ATM_NOT_DISPENSED: ATM_TAT_DAYS,
    CARD_DUPLICATE: None,
    LOAN_UNDISCLOSED_FEE: None,
    WRONG_MIN_BALANCE: None,
}
RULES = {
    UPI_FAILED: "RBI TAT 2019: failed UPI debit, beneficiary not credited. "
                "Auto-reversal by T+1; Rs 100 per day of delay after T+1.",
    ATM_NOT_DISPENSED: "RBI TAT 2019: ATM debit, cash not dispensed. "
                       "Auto-reversal by T+5; Rs 100 per day of delay after T+5.",
    CARD_DUPLICATE: "Duplicate card debit for one purchase: refund the duplicate charge. "
                    "No RBI per-day compensation applies.",
    LOAN_UNDISCLOSED_FEE: "RBI Fair Practices Code / Key Fact Statement: a charge not disclosed "
                          "in the KFS cannot be levied. Refund in full.",
    WRONG_MIN_BALANCE: "Minimum balance was maintained (savings Rs 5,000, current Rs 10,000), "
                       "so the charge was not leviable. Refund in full.",
}

TEST_TXN_AMOUNT = Decimal("12000.00")
TEST_TXN_AT = datetime(2026, 11, 20, 14, 5, tzinfo=IST)
TEST_PAYEE = "freshmart.store@okaxis"


@dataclass(frozen=True)
class ContactDetails:
    email: str
    phone: str


@dataclass(frozen=True)
class AnswerKeyRow:
    id: int
    txn_ref: str
    related_txn_ref: str | None
    customer_id: int
    account_id: int
    category: str
    txn_date: date
    tat_days: int | None
    as_of_date: date
    delay_days: int
    refund_amount: Decimal
    compensation_amount: Decimal
    rule: str


@dataclass(frozen=True)
class Planted:
    data: BankData
    answer_key: list[AnswerKeyRow]
    test_customer_id: int


# ---------- compensation maths (pure functions) ----------


def delay_days(txn_date: date, tat_days: int, as_of: date = AS_OF_DATE) -> int:
    """Whole days past the T+tat deadline. Reversal on the deadline day itself is on time."""
    return max(0, (as_of - txn_date).days - tat_days)


def compensation(txn_date: date, tat_days: int | None, as_of: date = AS_OF_DATE) -> Decimal:
    if tat_days is None:
        return Decimal("0.00")
    return seed.to_money(COMPENSATION_PER_DAY * delay_days(txn_date, tat_days, as_of))


# ---------- planting ----------


class _Planter:
    def __init__(self, base: BankData, rng: random.Random, fake: Faker) -> None:
        self.rng, self.fake = rng, fake
        self.factory = seed._TxnFactory(fake, rng)
        self.factory.refs = {t.txn_ref for t in base.transactions}
        self.factory.items = list(base.transactions)  # ids continue after the base rows
        self.owner = {a.id: a.customer_id for a in base.accounts}
        self.key: list[AnswerKeyRow] = []

    def add(self, category: str, related: str | None = None, **txn) -> Transaction:
        self.factory.add(**txn)
        t = self.factory.items[-1]
        txn_date = t.created_at.date()
        tat = TAT_DAYS[category]
        self.key.append(AnswerKeyRow(
            id=len(self.key) + 1, txn_ref=t.txn_ref, related_txn_ref=related,
            customer_id=self.owner[t.account_id], account_id=t.account_id, category=category,
            txn_date=txn_date, tat_days=tat, as_of_date=AS_OF_DATE,
            delay_days=delay_days(txn_date, tat) if tat else 0,
            refund_amount=t.amount, compensation_amount=compensation(txn_date, tat), rule=RULES[category],
        ))
        return t

    def when(self, latest: datetime = WINDOW_END) -> datetime:
        return seed.random_datetime(self.rng, WINDOW_START, latest)

    def when_pending(self, tat_days: int) -> datetime:
        """A time within the last PENDING_WINDOW_DAYS that is already overdue on AS_OF_DATE."""
        earliest = datetime.combine(AS_OF_DATE - timedelta(days=PENDING_WINDOW_DAYS), time(0, 0), IST)
        latest = datetime.combine(AS_OF_DATE - timedelta(days=tat_days + 1), time(23, 59, 59), IST)
        return seed.random_datetime(self.rng, earliest, latest)


def _vpa(p: _Planter) -> str:
    return f"{p.fake.first_name().lower()}{p.rng.randint(1, 999)}@{p.rng.choice(seed.UPI_HANDLES)}"


def _plant_upi(p: _Planter, accounts: list[Account], n: int) -> None:
    for _ in range(n):
        vpa = _vpa(p)
        p.add(UPI_FAILED, account_id=p.rng.choice(accounts).id, channel="UPI", direction="debit",
              amount=seed.random_amount(p.rng, 100, 25_000), status="pending", counterparty=vpa,
              description=f"UPI paid to {vpa}", created_at=p.when_pending(UPI_TAT_DAYS))


def _plant_atm(p: _Planter, accounts: list[Account], n: int) -> None:
    for _ in range(n):
        atm_id = f"ATM {p.fake.city()} {p.rng.randint(1000, 9999)}"
        p.add(ATM_NOT_DISPENSED, account_id=p.rng.choice(accounts).id, channel="ATM", direction="debit",
              amount=seed.to_money(p.rng.randrange(500, 20_001, 100)), status="success",
              counterparty=atm_id, description=f"Cash withdrawal at {atm_id}",
              created_at=p.when_pending(ATM_TAT_DAYS))


def _plant_card_duplicates(p: _Planter, accounts: list[Account], n: int) -> None:
    for _ in range(n):
        merchant = p.fake.company()
        common = dict(account_id=p.rng.choice(accounts).id, channel="CARD", direction="debit",
                      amount=seed.random_amount(p.rng, 99, 40_000), status="success",
                      counterparty=merchant, description=f"Debit card POS purchase at {merchant}")
        first_at = p.when(WINDOW_END - timedelta(minutes=10))
        p.factory.add(**common, created_at=first_at)  # the genuine charge: not a mistake
        original = p.factory.items[-1].txn_ref
        p.add(CARD_DUPLICATE, related=original, **common,
              created_at=first_at + timedelta(seconds=p.rng.randint(60, 300)))


def _plant_loan_fees(p: _Planter, loans: list[seed.Loan], n: int) -> None:
    for loan in p.rng.sample(loans, n):
        start = datetime.combine(loan.start_date, time(9, 0), IST)
        p.add(LOAN_UNDISCLOSED_FEE, account_id=loan.account_id, channel="FEE", direction="debit",
              amount=seed.to_money(p.rng.randrange(500, 5_001, 50)), status="success",
              counterparty=f"Loan {loan.loan_number}",
              description=f"Loan documentation charges - {loan.loan_number}",
              created_at=seed.random_datetime(p.rng, max(start, WINDOW_START), WINDOW_END))


def _plant_min_balance(p: _Planter, accounts: list[Account], n: int) -> None:
    funded = [a for a in accounts if a.balance >= seed.MIN_BALANCE[a.account_type]]
    for account in p.rng.sample(funded, n):
        p.add(WRONG_MIN_BALANCE, account_id=account.id, channel="FEE", direction="debit",
              amount=seed.to_money(p.rng.randint(100, 600)), status="success",
              counterparty="Bank charges", description=seed.MIN_BALANCE_FEE, created_at=p.when())


def _add_test_customer(p: _Planter, base: BankData, contact: ContactDetails) -> tuple[Customer, Account]:
    if any(c.email == contact.email for c in base.customers):
        raise ValueError("test customer email collides with a generated customer")
    customer = Customer(
        id=max(c.id for c in base.customers) + 1, full_name="Test Customer",
        email=contact.email, phone=contact.phone,
        pan=seed._unique(p.rng, {c.pan for c in base.customers}, seed._pan),
        city="Bengaluru", state="Karnataka", created_at=datetime(2024, 1, 15, 10, 0, tzinfo=IST),
    )
    numbers = {a.account_number for a in base.accounts}
    account = Account(
        id=max(a.id for a in base.accounts) + 1, customer_id=customer.id,
        account_number=seed._unique(p.rng, numbers, lambda r: r.choice("123456789") + seed._digits(r, 11)),
        ifsc=seed.IFSC_PREFIX + seed._digits(p.rng, 6), account_type="savings",
        balance=Decimal("50000.00"), opened_at=datetime(2024, 1, 15, 10, 30, tzinfo=IST),
    )
    p.owner[account.id] = customer.id
    p.add(UPI_FAILED, account_id=account.id, channel="UPI", direction="debit", amount=TEST_TXN_AMOUNT,
          status="pending", counterparty=TEST_PAYEE, description=f"UPI paid to {TEST_PAYEE}",
          created_at=TEST_TXN_AT)
    return customer, account


def plant(base: BankData, contact: ContactDetails, seed_value: int = seed.SEED) -> Planted:
    """Return base data plus planted mistakes, and the answer key. Same inputs, same output."""
    rng = random.Random(seed_value)
    fake = Faker("en_IN")
    fake.seed_instance(seed_value)
    counts = {category: rng.randint(PLANT_MIN, PLANT_MAX) for category in CATEGORIES}
    p = _Planter(base, rng, fake)
    _plant_upi(p, base.accounts, counts[UPI_FAILED] - 1)  # the test customer's case is the last one
    _plant_atm(p, base.accounts, counts[ATM_NOT_DISPENSED])
    _plant_card_duplicates(p, base.accounts, counts[CARD_DUPLICATE])
    _plant_loan_fees(p, base.loans, counts[LOAN_UNDISCLOSED_FEE])
    _plant_min_balance(p, base.accounts, counts[WRONG_MIN_BALANCE])
    customer, account = _add_test_customer(p, base, contact)
    data = BankData(base.customers + [customer], base.accounts + [account], base.loans, p.factory.items)
    return Planted(data, p.key, customer.id)
