"""Seed the mock bank with simulated Indian customers, accounts, loans and transactions.

Deterministic: Faker("en_IN") and random.Random are both seeded with 42, and all
dates come from fixed ranges (never "today"), so every run produces identical rows.

Usage:  uv run python seed.py            # rebuilds schemas "bank" and "bank_eval"
        uv run python seed.py --schema x # rebuilds "x" and "x_eval"
        uv run python seed.py --no-role  # hosted database whose user cannot create roles

main() also plants known mistakes (see plant.py) and writes their answer key to
the separate "<schema>_eval" schema. It needs TEST_CUSTOMER_EMAIL and
TEST_CUSTOMER_PHONE for the one real test customer.

Both schemas are DROPPED and recreated in one transaction. Nothing outside
them is touched, except the API's read-only role (MOCK_BANK_DB_USER), which is
created or updated and granted SELECT on the bank schema only. It gets no
access at all to the "<schema>_eval" answer key.

Run it on the host (it needs the admin DATABASE_URL); the API container only
has the read-only role's credentials.
"""

from __future__ import annotations

import argparse
import random
import sys
from dataclasses import astuple, dataclass, fields
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import psycopg
from app.config import (
    DEFAULT_SCHEMA,
    ApiRole,
    get_admin_database_url,
    get_api_role,
    get_test_contact,
    validate_schema,
)
from faker import Faker
from psycopg import sql

SEED = 42
N_CUSTOMERS = 200
N_LOANS = 60
N_TRANSACTIONS = 5_000

IST = timezone(timedelta(hours=5, minutes=30))
# Transactions fall inside this fixed 12-month window.
WINDOW_START = datetime(2025, 12, 1, tzinfo=IST)
WINDOW_END = datetime(2026, 11, 28, 23, 59, 59, tzinfo=IST)

IFSC_PREFIX = "RIQB0"  # fictional bank code, not a real IFSC
SCHEMA_SQL = Path(__file__).parent / "sql" / "schema.sql"
ANSWER_KEY_SQL = Path(__file__).parent / "sql" / "answer_key.sql"
PAISE = Decimal("0.01")

# Non-EMI channel weights for the "filler" transactions.
CHANNEL_WEIGHTS = {"UPI": 60, "CARD": 22, "ATM": 13, "FEE": 5}
LOAN_TERMS = {  # type: (tenure range in months, principal range in rupees, rate range %)
    "personal": ((12, 60), (50_000, 1_500_000), (10.5, 18.0)),
    "vehicle": ((36, 84), (300_000, 1_500_000), (8.5, 11.5)),
    "home": ((120, 240), (1_500_000, 8_000_000), (8.0, 9.75)),
}
MIN_BALANCE_FEE = "Minimum balance non-maintenance charges"
# Minimum balance per account type. Fees are only correct below it.
MIN_BALANCE = {"savings": Decimal("5000.00"), "current": Decimal("10000.00")}
FEE_TYPES = [
    ("SMS alert charges", (15, 25)),
    (MIN_BALANCE_FEE, (100, 600)),
    ("Debit card annual fee", (150, 500)),
    ("ATM decline charges (insufficient funds)", (20, 25)),
    ("Cheque book charges", (50, 150)),
]
UPI_HANDLES = ["okaxis", "oksbi", "okhdfcbank", "okicici", "ybl", "paytm", "ibl"]


@dataclass(frozen=True)
class Customer:
    id: int
    full_name: str
    email: str
    phone: str
    pan: str
    city: str
    state: str
    created_at: datetime


@dataclass(frozen=True)
class Account:
    id: int
    customer_id: int
    account_number: str
    ifsc: str
    account_type: str
    balance: Decimal
    opened_at: datetime


@dataclass(frozen=True)
class Loan:
    id: int
    loan_number: str
    customer_id: int
    account_id: int
    loan_type: str
    principal: Decimal
    interest_rate: Decimal
    tenure_months: int
    emi_amount: Decimal
    start_date: date
    status: str


@dataclass(frozen=True)
class Transaction:
    id: int
    txn_ref: str
    account_id: int
    loan_id: int | None
    channel: str
    direction: str
    amount: Decimal
    status: str
    counterparty: str
    description: str
    created_at: datetime


@dataclass(frozen=True)
class BankData:
    customers: list[Customer]
    accounts: list[Account]
    loans: list[Loan]
    transactions: list[Transaction]


# ---------- money and date maths (pure functions) ----------


def to_money(value: Decimal | float | int) -> Decimal:
    return Decimal(str(value)).quantize(PAISE, rounding=ROUND_HALF_UP)


def emi(principal: Decimal, annual_rate_pct: Decimal, tenure_months: int) -> Decimal:
    """Standard reducing-balance EMI: P * r * (1+r)^n / ((1+r)^n - 1)."""
    r = annual_rate_pct / Decimal(1200)
    growth = (1 + r) ** tenure_months
    return to_money(principal * r * growth / (growth - 1))


def add_months(d: date, months: int) -> date:
    """Shift a date by whole months. Days are kept at 28 or less, so no clamping is needed."""
    month_index = d.month - 1 + months
    return date(d.year + month_index // 12, month_index % 12 + 1, d.day)


def random_datetime(rng: random.Random, start: datetime, end: datetime) -> datetime:
    span = int((end - start).total_seconds())
    return start + timedelta(seconds=rng.randint(0, span))


def random_amount(rng: random.Random, low: float, high: float) -> Decimal:
    return to_money(rng.uniform(low, high))


# ---------- generators ----------


def _digits(rng: random.Random, n: int) -> str:
    return "".join(rng.choice("0123456789") for _ in range(n))


def _pan(rng: random.Random) -> str:
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    # 4th character "P" marks an individual's PAN.
    head = "".join(rng.choice(letters) for _ in range(3)) + "P" + rng.choice(letters)
    return head + _digits(rng, 4) + rng.choice(letters)


def _unique(rng: random.Random, seen: set[str], make) -> str:
    while True:
        value = make(rng)
        if value not in seen:
            seen.add(value)
            return value


def make_customers(fake: Faker, rng: random.Random) -> list[Customer]:
    pans: set[str] = set()
    customers = []
    for cid in range(1, N_CUSTOMERS + 1):
        first, last = fake.first_name(), fake.last_name()
        customers.append(
            Customer(
                id=cid,
                full_name=f"{first} {last}",
                email=f"{first}.{last}{cid}@example.com".lower().replace(" ", ""),
                phone="+91" + rng.choice("6789") + _digits(rng, 9),
                pan=_unique(rng, pans, _pan),
                city=fake.city(),
                state=fake.state(),
                created_at=random_datetime(
                    rng, datetime(2018, 1, 1, tzinfo=IST), datetime(2025, 6, 30, tzinfo=IST)
                ),
            )
        )
    return customers


def make_accounts(customers: list[Customer], rng: random.Random) -> list[Account]:
    numbers: set[str] = set()
    accounts = []
    for customer in customers:
        n_accounts = 2 if rng.random() < 0.5 else 1
        for i in range(n_accounts):
            accounts.append(
                Account(
                    id=len(accounts) + 1,
                    customer_id=customer.id,
                    account_number=_unique(rng, numbers, lambda r: r.choice("123456789") + _digits(r, 11)),
                    ifsc=IFSC_PREFIX + _digits(rng, 6),
                    account_type="savings" if i == 0 or rng.random() < 0.6 else "current",
                    balance=random_amount(rng, 500, 400_000),
                    opened_at=random_datetime(rng, customer.created_at, datetime(2025, 9, 30, tzinfo=IST)),
                )
            )
    return accounts


def make_loans(customers: list[Customer], accounts: list[Account], rng: random.Random) -> list[Loan]:
    primary_account = {}
    for account in accounts:
        primary_account.setdefault(account.customer_id, account)
    borrowers = rng.sample(customers, N_LOANS)
    loans = []
    for borrower in sorted(borrowers, key=lambda c: c.id):
        loan_type = rng.choices(["personal", "vehicle", "home"], weights=[50, 30, 20])[0]
        (t_lo, t_hi), (p_lo, p_hi), (r_lo, r_hi) = LOAN_TERMS[loan_type]
        tenure = rng.randint(t_lo, t_hi)
        principal = to_money(rng.randrange(p_lo, p_hi, 5_000))
        rate = to_money(rng.uniform(r_lo, r_hi))
        # Start early enough that at least one EMI falls inside the window.
        start = date(rng.randint(2022, 2026), rng.randint(1, 12), rng.randint(1, 28))
        start = min(start, date(2026, 9, 28))
        if add_months(start, tenure) < WINDOW_START.date():
            start = add_months(WINDOW_START.date(), -tenure + rng.randint(1, 6))
        loans.append(
            Loan(
                id=len(loans) + 1,
                loan_number=f"LN{start:%Y%m}{len(loans) + 1:05d}",
                customer_id=borrower.id,
                account_id=primary_account[borrower.id].id,
                loan_type=loan_type,
                principal=principal,
                interest_rate=rate,
                tenure_months=tenure,
                emi_amount=emi(principal, rate, tenure),
                start_date=start,
                status="active" if add_months(start, tenure) > WINDOW_END.date() else "closed",
            )
        )
    return loans


def emi_dates(loan: Loan) -> list[date]:
    """Due dates (one month after start, then monthly) that fall inside the window."""
    dates = []
    for k in range(1, loan.tenure_months + 1):
        due = add_months(loan.start_date, k)
        if due > WINDOW_END.date():
            break
        if due >= WINDOW_START.date():
            dates.append(due)
    return dates


class _TxnFactory:
    """Builds transactions with sequential ids and unique channel-prefixed refs."""

    PREFIX = {"UPI": "UPI", "ATM": "ATM", "CARD": "CRD", "LOAN_EMI": "EMI", "FEE": "FEE"}

    def __init__(self, fake: Faker, rng: random.Random) -> None:
        self.fake, self.rng = fake, rng
        self.refs: set[str] = set()
        self.items: list[Transaction] = []

    def add(self, *, account_id: int, channel: str, direction: str, amount: Decimal, status: str,
            counterparty: str, description: str, created_at: datetime, loan_id: int | None = None) -> None:
        ref = _unique(self.rng, self.refs, lambda r: self.PREFIX[channel] + _digits(r, 12))
        self.items.append(
            Transaction(len(self.items) + 1, ref, account_id, loan_id, channel, direction,
                        amount, status, counterparty, description, created_at)
        )


def _add_emis(f: _TxnFactory, loans: list[Loan]) -> None:
    for loan in loans:
        for due in emi_dates(loan):
            f.add(
                account_id=loan.account_id, loan_id=loan.id, channel="LOAN_EMI", direction="debit",
                amount=loan.emi_amount, status="failed" if f.rng.random() < 0.03 else "success",
                counterparty=f"Loan {loan.loan_number}",
                description=f"{loan.loan_type.title()} loan EMI {due:%b %Y}",
                created_at=datetime(due.year, due.month, due.day, 6, f.rng.randint(0, 59), tzinfo=IST),
            )


def _add_filler(f: _TxnFactory, accounts: list[Account], count: int) -> None:
    rng, fake = f.rng, f.fake
    channels, weights = zip(*CHANNEL_WEIGHTS.items())
    for _ in range(count):
        account = rng.choice(accounts)
        channel = rng.choices(channels, weights=weights)[0]
        when = random_datetime(rng, WINDOW_START, WINDOW_END)
        if channel == "UPI":
            credit = rng.random() < 0.3
            vpa = f"{fake.first_name().lower()}{rng.randint(1, 999)}@{rng.choice(UPI_HANDLES)}"
            # No "pending" here: a pending UPI debit is a planted mistake (see plant.py).
            status = rng.choices(["success", "failed"], weights=[94, 6])[0]
            f.add(account_id=account.id, channel="UPI", direction="credit" if credit else "debit",
                  amount=random_amount(rng, 10, 25_000), status=status, counterparty=vpa,
                  description=f"UPI {'received from' if credit else 'paid to'} {vpa}", created_at=when)
        elif channel == "CARD":
            merchant = fake.company()
            status = rng.choices(["success", "failed", "reversed"], weights=[95, 3, 2])[0]
            f.add(account_id=account.id, channel="CARD", direction="debit",
                  amount=random_amount(rng, 99, 40_000), status=status, counterparty=merchant,
                  description=f"Debit card POS purchase at {merchant}", created_at=when)
        elif channel == "ATM":
            atm_id = f"ATM {fake.city()} {rng.randint(1000, 9999)}"
            status = rng.choices(["success", "failed"], weights=[96, 4])[0]
            f.add(account_id=account.id, channel="ATM", direction="debit",
                  amount=to_money(rng.randrange(500, 20_001, 100)), status=status,
                  counterparty=atm_id, description=f"Cash withdrawal at {atm_id}", created_at=when)
        else:
            fee_name, (lo, hi) = rng.choice(FEE_TYPES)
            if fee_name == MIN_BALANCE_FEE and account.balance >= MIN_BALANCE[account.account_type]:
                # A min-balance fee on a funded account is a planted mistake, never filler.
                fee_name, (lo, hi) = rng.choice([ft for ft in FEE_TYPES if ft[0] != MIN_BALANCE_FEE])
            f.add(account_id=account.id, channel="FEE", direction="debit",
                  amount=to_money(rng.randint(lo, hi)), status="success",
                  counterparty="Bank charges", description=fee_name, created_at=when)


def generate(seed: int = SEED) -> BankData:
    """Build the full dataset in memory. Same seed, same data."""
    fake = Faker("en_IN")
    fake.seed_instance(seed)
    rng = random.Random(seed)
    customers = make_customers(fake, rng)
    accounts = make_accounts(customers, rng)
    loans = make_loans(customers, accounts, rng)
    factory = _TxnFactory(fake, rng)
    _add_emis(factory, loans)
    filler = N_TRANSACTIONS - len(factory.items)
    if filler <= 0:
        raise RuntimeError("EMI transactions alone exceed N_TRANSACTIONS")
    _add_filler(factory, accounts, filler)
    return BankData(customers, accounts, loans, factory.items)


# ---------- database ----------


def _insert(cur: psycopg.Cursor, table: str, rows: list) -> None:
    columns = [f.name for f in fields(rows[0])]
    stmt = sql.SQL("COPY {} ({}) FROM STDIN").format(
        sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns))
    )
    with cur.copy(stmt) as copy:
        for row in rows:
            copy.write_row(astuple(row))


def eval_schema_for(schema: str) -> str:
    """The answer key's schema: kept apart from the bank schema the API can read."""
    return validate_schema(f"{schema}_eval")


def _recreate(cur: psycopg.Cursor, schema: str, ddl: Path) -> None:
    ident = sql.Identifier(schema)
    cur.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(ident))
    cur.execute(sql.SQL("CREATE SCHEMA {}").format(ident))
    cur.execute(sql.SQL("SET LOCAL search_path TO {}").format(ident))
    cur.execute(ddl.read_text())


def ensure_api_role(conn: psycopg.Connection, role: ApiRole) -> None:
    """Create or update the API's login role: no special powers, read-only sessions.
    Table access comes only from the grants in load()."""
    ident = sql.Identifier(validate_schema(role.user))
    attrs = sql.SQL("LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS")
    with conn.transaction(), conn.cursor() as cur:
        exists = cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role.user,)).fetchone()
        superuser = cur.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()[0]
        if exists and not superuser:
            attrs = sql.SQL("LOGIN")  # only a superuser may restate SUPERUSER etc.; set at creation
        verb = sql.SQL("ALTER ROLE" if exists else "CREATE ROLE")
        cur.execute(sql.SQL("{} {} {} PASSWORD {}").format(verb, ident, attrs, sql.Literal(role.password)))
        cur.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(ident))


def _grant_read(cur: psycopg.Cursor, schema: str, role: str) -> None:
    schema_id, role_id = sql.Identifier(schema), sql.Identifier(validate_schema(role))
    cur.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(schema_id, role_id))
    cur.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(schema_id, role_id))


def load(conn: psycopg.Connection, data: BankData, schema: str = DEFAULT_SCHEMA,
         answer_key: list | None = None, api_role: str | None = None) -> None:
    """Drop and recreate `schema` (and `<schema>_eval` when an answer key is given),
    then insert everything, all in one transaction. `api_role` gets SELECT on
    `schema` only; the eval schema is granted to nobody."""
    validate_schema(schema)
    with conn.transaction(), conn.cursor() as cur:
        _recreate(cur, schema, SCHEMA_SQL)
        _insert(cur, "customers", data.customers)
        _insert(cur, "accounts", data.accounts)
        _insert(cur, "loans", data.loans)
        _insert(cur, "transactions", data.transactions)
        if api_role is not None:
            _grant_read(cur, schema, api_role)
        if answer_key is not None:
            eval_schema = eval_schema_for(schema)
            _recreate(cur, eval_schema, ANSWER_KEY_SQL)
            _insert(cur, "answer_key", answer_key)
            # New schemas grant nothing to PUBLIC already; this makes the intent explicit.
            cur.execute(sql.SQL("REVOKE ALL ON SCHEMA {} FROM PUBLIC").format(sql.Identifier(eval_schema)))


def answer_key_report(conn: psycopg.Connection, schema: str = DEFAULT_SCHEMA) -> list[tuple]:
    """Rows of (category, count, total refund, total compensation) from the answer key."""
    stmt = sql.SQL(
        "SELECT category, count(*), sum(refund_amount), sum(compensation_amount) "
        "FROM {}.answer_key GROUP BY category ORDER BY category"
    ).format(sql.Identifier(eval_schema_for(schema)))
    return conn.execute(stmt).fetchall()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--schema", default=DEFAULT_SCHEMA)
    parser.add_argument("--no-role", action="store_true", help="don't create the read-only API role")
    args = parser.parse_args()
    import plant  # imported here because plant.py itself imports this module

    email, phone = get_test_contact()
    role = None if args.no_role else get_api_role()
    planted = plant.plant(generate(), plant.ContactDetails(email, phone))
    data = planted.data
    with psycopg.connect(get_admin_database_url()) as conn:
        if role:
            ensure_api_role(conn, role)
        load(conn, data, args.schema, planted.answer_key, api_role=role.user if role else None)
        report = answer_key_report(conn, args.schema)
    print(
        f"Seeded schema {args.schema!r}: {len(data.customers)} customers, "
        f"{len(data.accounts)} accounts, {len(data.loans)} loans, "
        f"{len(data.transactions)} transactions"
    )
    if role:
        print(f"API role {role.user!r}: SELECT on {args.schema!r} only")
    print(f"Answer key in {eval_schema_for(args.schema)!r} (test customer id {planted.test_customer_id}):")
    print(f"  {'category':<26} {'count':>5} {'refund (Rs)':>14} {'compensation (Rs)':>18}")
    for category, count, refund, comp in report:
        print(f"  {category:<26} {count:>5} {refund:>14,.2f} {comp:>18,.2f}")


if __name__ == "__main__":
    # Register this script as "seed" so `import seed` in plant.py reuses it
    # instead of loading a second copy of the module.
    sys.modules.setdefault("seed", sys.modules["__main__"])
    main()
