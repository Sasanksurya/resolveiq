"""Verify: check a complaint against the bank's own records. No LLM.

Given a customer ID and (optionally) a transaction ref, read the mock bank and
decide whether the data shows one of five bank mistakes. If it does, attach the
code-computed refund, compensation and deadline from money.py. If it does not,
or Verify cannot tell, return verified=False with reasons: the case goes to a
human instead of anyone guessing.

Written from the bank's API only (never imports services/mock-bank/plant.py),
and read-only: it never writes to the bank. Bank descriptions copied into facts are
redacted (a counterparty UPI ID is a third party's personal data).

BankUnavailable is NOT caught here. It is temporary, so the caller (the
pipeline) decides whether to retry or hand the case to a human.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date, timedelta
from decimal import Decimal

from riq_pipeline import clause_selection, money
from riq_pipeline.bank_client import BankBadResponse, BankClient, BankNotFound
from riq_pipeline.schemas import Customer, Fact, Loan, MistakeType, Transaction, VerifiedFacts

MIN_BALANCE_FEE = "Minimum balance non-maintenance charges"
MIN_BALANCE: dict[str, Decimal] = {"savings": Decimal("5000.00"), "current": Decimal("10000.00")}
# Same card, same merchant, same amount within this window = one purchase charged twice.
DUPLICATE_WINDOW = timedelta(minutes=10)
# Loan charges the bank discloses to borrowers. The mock bank has no Key Fact Statement
# (KFS) endpoint, so the list lives here. Any other charge on a loan was not disclosed.
DISCLOSED_LOAN_CHARGES = frozenset({"Loan processing fee", "Loan prepayment charges"})

RULES: dict[MistakeType, str] = {
    MistakeType.UPI_FAILED_NO_CREDIT: "RBI TAT 2019: failed UPI debit, beneficiary not credited. "
                                      "Reverse by T+1; Rs 100 per day of delay after that.",
    MistakeType.ATM_NOT_DISPENSED: "RBI TAT 2019: ATM debit, cash not dispensed. "
                                   "Reverse by T+5; Rs 100 per day of delay after that.",
    MistakeType.CARD_DUPLICATE: "Duplicate card debit for one purchase: refund the duplicate. "
                                "No RBI per-day compensation applies.",
    MistakeType.LOAN_UNDISCLOSED_FEE: "RBI Fair Practices Code / Key Fact Statement: a charge not "
                                      "disclosed in the KFS cannot be levied. Refund in full.",
    MistakeType.WRONG_MIN_BALANCE_CHARGE: "Minimum balance was maintained (savings Rs 5,000, "
                                          "current Rs 10,000), so the charge was not leviable. "
                                          "Refund in full.",
}

# Loans sanctioned before the KFS rules (or of unknown date): no KFS to point to.
RULE_LOAN_FEE_BEFORE_KFS = ("RBI Fair Practices Code: levying a charge later without having "
                            "disclosed it to the borrower is an unfair practice. Refund in full.")

Siblings = Callable[[], list[Transaction]]  # other transactions on the same account, fetched lazily


# ---------- public entry point ----------


def verify(client: BankClient, customer_id: int, txn_ref: str | None = None,
           claimed_issue: MistakeType | None = None, as_of: date | None = None) -> VerifiedFacts:
    """Return verified facts and computed amounts, or verified=False with reasons."""
    as_of = as_of or money.as_of_date()
    try:
        customer = client.get_customer(customer_id)
    except BankNotFound:
        return _unverified(customer_id, as_of, "Customer not found at the bank.")
    except BankBadResponse as exc:
        return _unverified(customer_id, as_of, f"Bank returned an unexpected response: {exc}")
    if txn_ref:
        return _verify_ref(client, customer, txn_ref.strip(), claimed_issue, as_of)
    return _verify_by_scan(client, customer, claimed_issue, as_of)


def _verify_ref(client: BankClient, customer: Customer, txn_ref: str,
                claimed: MistakeType | None, as_of: date) -> VerifiedFacts:
    try:
        txn = client.get_transaction(txn_ref)
    except BankNotFound:
        return _unverified(customer.id, as_of, f"Transaction {txn_ref} not found at the bank.")
    except BankBadResponse as exc:
        return _unverified(customer.id, as_of, f"Bank returned an unexpected response: {exc}")
    if customer.account(txn.account_id) is None:
        return _unverified(customer.id, as_of,
                           f"Transaction {txn_ref} is not on any of this customer's accounts.")
    siblings = _cached(lambda: list(client.iter_transactions(txn.account_id)))
    return _with_claim_check(assess(customer, txn, siblings, claimed, as_of), claimed)


def _verify_by_scan(client: BankClient, customer: Customer, claimed: MistakeType | None,
                    as_of: date) -> VerifiedFacts:
    """No txn ref given: look for exactly one transaction that shows a bank mistake."""
    if claimed is MistakeType.ATM_NOT_DISPENSED:
        return _unverified(customer.id, as_of, "An ATM cash-not-dispensed claim needs the "
                           "transaction ref: every ATM withdrawal looks successful in bank data.")
    found: dict[str, VerifiedFacts] = {}
    for account in customer.accounts:
        txns = list(client.iter_transactions(account.id))
        for txn in txns:
            result = assess(customer, txn, lambda txns=txns: txns, None, as_of)
            if result.verified and (claimed is None or result.mistake_type is claimed):
                found.setdefault(result.txn_ref or txn.txn_ref, result)
    if len(found) == 1:
        return next(iter(found.values()))
    if not found:
        return _unverified(customer.id, as_of,
                           "No transaction on this customer's accounts shows a bank mistake.")
    refs = ", ".join(f"{ref} ({r.mistake_type})" for ref, r in sorted(found.items()))
    return _unverified(customer.id, as_of,
                       f"Several transactions could be the one complained about: {refs}. "
                       "An analyst must pick one.")


# ---------- per-transaction assessment ----------


def assess(customer: Customer, txn: Transaction, siblings: Siblings,
           claimed: MistakeType | None, as_of: date) -> VerifiedFacts:
    """Decide what, if anything, the bank got wrong on this one transaction."""
    if txn.channel == "UPI":
        return _check_upi(customer, txn, as_of)
    if txn.channel == "ATM":
        return _check_atm(customer, txn, claimed, as_of)
    if txn.channel == "CARD":
        return _check_card_duplicate(customer, txn, siblings(), as_of)
    if txn.channel == "FEE" and txn.description == MIN_BALANCE_FEE:
        return _check_min_balance(customer, txn, as_of)
    if txn.channel == "FEE" and _loan_named_in(customer, txn) is not None:
        return _check_loan_fee(customer, txn, as_of)
    return _unverified(customer.id, as_of, f"{_kind(txn)} is not one of the mistake types Verify "
                       "can check; an analyst must review it.", txn)


def _check_upi(customer: Customer, txn: Transaction, as_of: date) -> VerifiedFacts:
    if txn.direction != "debit":
        return _unverified(customer.id, as_of, "This UPI transaction is a credit, not a debit.", txn)
    if txn.status != "pending":
        return _unverified(customer.id, as_of, _settled_reason(txn), txn)
    return _tat_case(customer, txn, MistakeType.UPI_FAILED_NO_CREDIT, as_of,
                     Fact(label="Bank status", value="Debited, still pending: beneficiary not credited"))


def _check_atm(customer: Customer, txn: Transaction, claimed: MistakeType | None,
               as_of: date) -> VerifiedFacts:
    if txn.status != "success":
        return _unverified(customer.id, as_of, _settled_reason(txn), txn)
    if claimed is not MistakeType.ATM_NOT_DISPENSED:
        return _unverified(customer.id, as_of, "The bank shows a successful ATM withdrawal. Bank "
                           "data cannot show whether cash came out; a cash-not-dispensed claim is "
                           "needed before this can be treated as a bank mistake.", txn)
    result = _tat_case(customer, txn, MistakeType.ATM_NOT_DISPENSED, as_of,
                       Fact(label="Bank status", value="Debited, not reversed"))
    result.needs_analyst_check = True
    result.facts.append(Fact(label="Cash dispensed?", value="Not confirmable from bank data: "
                             "check the ATM's electronic journal before approving"))
    return result


def _check_card_duplicate(customer: Customer, txn: Transaction, siblings: list[Transaction],
                          as_of: date) -> VerifiedFacts:
    if txn.direction != "debit" or txn.status != "success":
        return _unverified(customer.id, as_of, _settled_reason(txn), txn)
    twin = _nearest_twin(txn, siblings)
    if twin is None:
        return _unverified(customer.id, as_of, "No second charge for the same amount at the same "
                           f"merchant within {_minutes(DUPLICATE_WINDOW)} minutes: this looks like a "
                           "single, genuine purchase.", txn)
    original, duplicate = sorted((txn, twin), key=lambda t: (t.created_at, t.id))
    result = _refund_case(customer, duplicate, MistakeType.CARD_DUPLICATE, as_of)
    result.related_txn_ref = original.txn_ref
    gap = int((duplicate.created_at - original.created_at).total_seconds())
    result.facts += [Fact(label="Original charge", value=f"{original.txn_ref} at {_ist(original)}"),
                     Fact(label="Duplicate charge", value=f"{duplicate.txn_ref}, {gap} seconds later")]
    return result


def _check_min_balance(customer: Customer, txn: Transaction, as_of: date) -> VerifiedFacts:
    account = customer.account(txn.account_id)
    assert account is not None  # ownership is checked before assess() is called
    minimum = MIN_BALANCE[account.account_type]
    balance_fact = Fact(label="Account balance", value=f"Rs {account.balance:,} "
                        f"({account.account_type}, minimum Rs {minimum:,})")
    if account.balance < minimum:
        return _unverified(customer.id, as_of, "The balance is below the minimum, so the charge "
                           "looks correct.", txn, [balance_fact])
    result = _refund_case(customer, txn, MistakeType.WRONG_MIN_BALANCE_CHARGE, as_of)
    result.account_type = account.account_type
    result.facts += [balance_fact, Fact(label="Note", value="Uses the current balance: the bank "
                                        "API has no balance history")]
    return result


def _check_loan_fee(customer: Customer, txn: Transaction, as_of: date) -> VerifiedFacts:
    loan = _loan_named_in(customer, txn)
    assert loan is not None
    charge = txn.description.split(" - ")[0].strip()
    loan_fact = Fact(label="Loan", value=f"{loan.loan_number} (debits account {loan.account_id})")
    if charge in DISCLOSED_LOAN_CHARGES:
        return _unverified(customer.id, as_of, f"'{charge}' is a disclosed loan charge, "
                           "so it can be charged.", txn, [loan_fact])
    result = _refund_case(customer, txn, MistakeType.LOAN_UNDISCLOSED_FEE, as_of)
    result.loan_type, result.loan_sanctioned_on = loan.loan_type, loan.start_date
    kfs = clause_selection.kfs_applies(loan.loan_type, loan.start_date)
    if not kfs:
        result.rule = RULE_LOAN_FEE_BEFORE_KFS
    result.facts += [loan_fact,
                     Fact(label="Loan sanctioned", value=f"{loan.start_date or 'date unknown'}"),
                     Fact(label="Disclosed in KFS?" if kfs else "Disclosed to the borrower?",
                          value=f"No: '{charge}' is not a disclosed charge")]
    return result


# ---------- building results ----------


def _tat_case(customer: Customer, txn: Transaction, kind: MistakeType, as_of: date,
              status_fact: Fact) -> VerifiedFacts:
    """UPI and ATM: refund plus Rs 100 per day after the T+TAT deadline."""
    tat = money.TAT_DAYS[kind]
    assert tat is not None
    result = _refund_case(customer, txn, kind, as_of)
    t = result.txn_date
    assert t is not None
    result.tat_days = tat
    result.deadline = money.deadline(t, tat)
    result.delay_days = money.delay_days(t, tat, as_of)
    result.compensation = money.compensation(t, tat, as_of)
    result.facts += [status_fact,
                     Fact(label="Reversal deadline", value=f"{result.deadline} (T+{tat})"),
                     Fact(label="Days late", value=f"{result.delay_days} as of {as_of}")]
    return result


def _refund_case(customer: Customer, txn: Transaction, kind: MistakeType,
                 as_of: date) -> VerifiedFacts:
    return VerifiedFacts(
        verified=True, customer_id=customer.id, mistake_type=kind, txn_ref=txn.txn_ref,
        txn_date=money.txn_date_ist(txn.created_at), as_of_date=as_of,
        refund=money.refund(txn.amount), compensation=money.to_money(0),
        facts=_txn_facts(txn), rule=RULES[kind],
    )


def _unverified(customer_id: int, as_of: date, reason: str, txn: Transaction | None = None,
                extra: Iterable[Fact] = ()) -> VerifiedFacts:
    facts = (_txn_facts(txn) if txn else []) + list(extra)
    return VerifiedFacts(verified=False, customer_id=customer_id, as_of_date=as_of,
                         txn_ref=txn.txn_ref if txn else None, facts=facts, reasons=[reason])


def _with_claim_check(result: VerifiedFacts, claimed: MistakeType | None) -> VerifiedFacts:
    """Bank data decides the type; if it differs from the customer's claim, flag it."""
    if result.verified and claimed is not None and result.mistake_type is not claimed:
        result.needs_analyst_check = True
        result.facts.append(Fact(label="Customer's claim", value=f"{claimed}, but bank data shows "
                                 f"{result.mistake_type}"))
    return result


# ---------- small helpers ----------


def _nearest_twin(txn: Transaction, siblings: list[Transaction]) -> Transaction | None:
    twins = [s for s in siblings
             if s.id != txn.id and s.channel == "CARD" and s.direction == "debit"
             and s.status == "success" and s.counterparty == txn.counterparty
             and s.amount == txn.amount and abs(s.created_at - txn.created_at) <= DUPLICATE_WINDOW]
    return min(twins, key=lambda s: abs(s.created_at - txn.created_at), default=None)


def _loan_named_in(customer: Customer, txn: Transaction) -> Loan | None:
    return next((loan for loan in customer.loans if loan.loan_number in txn.description), None)


def _settled_reason(txn: Transaction) -> str:
    return {
        "success": f"The bank shows this {txn.channel} payment as successful, not failed.",
        "failed": "The bank shows this transaction as failed: no money left the account.",
        "reversed": "The bank has already reversed this transaction.",
        "pending": "The transaction is still pending at the bank.",
    }[txn.status]


def _txn_facts(txn: Transaction) -> list[Fact]:
    return [Fact(label="Transaction", value=txn.txn_ref),
            Fact(label="What", value=f"{txn.channel} {txn.direction}: {_safe(txn.description)}"),
            Fact(label="Amount", value=f"Rs {txn.amount:,}"),
            Fact(label="Status at bank", value=txn.status),
            Fact(label="When (IST)", value=_ist(txn))]


def _ist(txn: Transaction) -> str:
    return txn.created_at.astimezone(money.IST).strftime("%Y-%m-%d %H:%M:%S")


def _kind(txn: Transaction) -> str:
    return f"A {txn.channel} {txn.direction} ({_safe(txn.description)})"


def _safe(bank_text: str) -> str:
    """Bank descriptions can name a third party (e.g. "UPI paid to ramesh72@oksbi").
    Facts are stored and audited, so they get the same redaction as complaint text."""
    from riq_pipeline.redact import redact  # lazy: loading spaCy is only needed when facts are built

    return redact(bank_text).text


def _minutes(delta: timedelta) -> int:
    return int(delta.total_seconds() // 60)


def _cached(fetch: Siblings) -> Siblings:
    box: list[list[Transaction]] = []

    def get() -> list[Transaction]:
        if not box:
            box.append(fetch())
        return box[0]

    return get
