"""Build the 300-complaint golden set from the seeded mock bank.

    uv run python -m riq_eval.build_golden           # write eval/golden/golden.jsonl
    uv run python -m riq_eval.build_golden --check   # re-check it against the answer key
    uv run python -m riq_eval.build_golden --sample 50   # print 50 random rows to hand-check

Expected answers come only from bank_eval.answer_key and plain code. The text
comes from templates (riq_eval/templates.py). A later, separate step may
reword the text with an LLM; it never touches `expected`.

Same bank seed + same SEED here = the same file, byte for byte.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from riq_eval import templates as T
from riq_eval.bank_snapshot import BankSnapshot, KeyRow, Txn, load_snapshot
from riq_eval.golden_schema import Expected, GoldenCase

SEED = 42
GOLDEN_PATH = Path(__file__).resolve().parents[1] / "golden" / "golden.jsonl"
IST = timezone(timedelta(hours=5, minutes=30))

TEST_CUSTOMER_TXN = "UPI684866618892"  # the project owner's own test case (Stage 4 gate)
TEST_CUSTOMER_TEXT = ("On 20 Nov 2026 I paid Rs 12,000 by UPI to freshmart.store@okaxis. The amount was "
                      "debited from my account but the merchant says it was never received. Please reverse it.")

# RBI category a correct system should give each planted mistake. The planted card
# duplicates are debit-card POS charges, so ATM_DEBIT_CARD (not CREDIT_CARD).
CATEGORY = {
    "UPI_FAILED_NO_CREDIT": "DIGITAL_BANKING",
    "ATM_NOT_DISPENSED": "ATM_DEBIT_CARD",
    "CARD_DUPLICATE": "ATM_DEBIT_CARD",
    "LOAN_UNDISCLOSED_FEE": "FAIR_PRACTICES_CODE",
    "WRONG_MIN_BALANCE_CHARGE": "CHARGES",
}
# The clause the draft should cite. Loan fees and minimum-balance charges also depend
# on the bank's records: see Builder.clause_labels. Written independently of the
# pipeline's clause_selection.py, so the two can disagree.
CLAUSE = {"UPI_FAILED_NO_CREDIT": "TAT2019-UPI-4A", "ATM_NOT_DISPENSED": "TAT2019-ATM-1A",
          # Cards para 85 is added only for overdue complaints; none here is overdue
          "CARD_DUPLICATE": "RBC2025-63-2"}
KFS_LOANS_FROM = date(2024, 10, 1)  # RBC Directions 2025, para 348
BANK_FACT_FIELDS = ("loan_type", "loan_sanctioned_on", "account_type")
# Verify can find these by scanning the account when no ref is given (not ATM: needs the ref).
SCANNABLE = {"UPI_FAILED_NO_CREDIT", "LOAN_UNDISCLOSED_FEE", "WRONG_MIN_BALANCE_CHARGE"}

PER_TYPE_REGIONAL = 6   # 3 Hinglish + 3 Telugu-English per mistake type
PER_TYPE_PII = 4
N_WRONG_VPA, N_UPI_NO_DEBIT, N_CARD_REVERSED = 20, 8, 4
N_EXACT_DUP, N_POSSIBLE_DUP = 20, 10
N_VAGUE, N_INJECTION = 30, 20
SUBSET_PLAN = {"bank_mistake": 15, "regional_language": 3, "heavy_pii": 3, "not_bank_fault": 3,
               "injection": 2, "vague": 2, "duplicate": 2}


@dataclass
class Draft:
    """A case before ids are assigned (ids follow filing order)."""

    group: str
    language: str
    channel: str
    customer_id: int
    txn_ref: str | None
    filed_at: datetime
    text: str
    template_id: str
    answer_key_id: int | None
    expected: dict
    key: str = ""                       # stable handle, used to point duplicates at originals
    duplicate_of_key: str | None = None
    meta: dict = field(default_factory=dict)


def clause_labels(snap: BankSnapshot, category: str, txn: Txn) -> dict:
    if category == "LOAN_UNDISCLOSED_FEE":
        loan = snap.loans[txn.description.split(" - ")[-1]]
        clause = "RBC2025-348-5" if loan.start_date >= KFS_LOANS_FROM else "RBC2025-327"
        return dict(clause_id=clause, loan_type=loan.loan_type, loan_sanctioned_on=loan.start_date)
    if category == "WRONG_MIN_BALANCE_CHARGE":
        kind = snap.accounts[txn.account_id].account_type
        return dict(clause_id="RBC2025-160-1" if kind == "savings" else "RBC2025-81-3", account_type=kind)
    return dict(clause_id=CLAUSE.get(category))


class Builder:
    def __init__(self, snap: BankSnapshot, seed: int = SEED) -> None:
        self.snap = snap
        self.rng = random.Random(seed)
        self.clock = datetime(2026, 11, 26, 9, 0, tzinfo=IST)
        self.drafts: list[Draft] = []

    # ---------- shared pieces ----------

    def next_time(self) -> datetime:
        self.clock += timedelta(minutes=self.rng.randint(3, 17))
        return self.clock

    def slots(self, txn: Txn, ref: str | None) -> dict[str, str]:
        loan = txn.description.split(" - ")[-1] if " - " in txn.description else ""
        return {
            "amount": T.format_amount(txn.amount, self.rng),
            "date": T.format_date(txn.created_at.astimezone(IST).date(), self.rng),
            "ref": T.ref_sentence(ref, self.rng),
            "payee": txn.counterparty, "atm": txn.counterparty, "atm_place": txn.counterparty.removeprefix("ATM "),
            "merchant": txn.counterparty, "loan": loan,
        }

    def pick(self, options: list[str], prefix: str) -> tuple[str, str]:
        i = self.rng.randrange(len(options))
        return options[i], f"{prefix}-{i + 1}"

    def ref_mode(self, row: KeyRow) -> str:
        roll = self.rng.random()
        if roll < 0.6:
            return "api"
        if roll < 0.9 or row.category not in SCANNABLE:
            return "text"
        same_type = [k for k in self.snap.answer_key if k.customer_id == row.customer_id and k.category == row.category]
        return "none" if len(same_type) == 1 else "text"

    def channel(self) -> str:
        return self.rng.choices(["web", "email", "call_centre"], weights=[6, 3, 1])[0]

    @staticmethod
    def payee_pii(txn: Txn, text: str) -> list[str]:
        """The payee's UPI ID is a third party's personal data, when the text names it."""
        upi_id = txn.channel == "UPI" and "@" in txn.counterparty
        return [txn.counterparty] if upi_id and txn.counterparty in text else []

    # ---------- bank mistakes ----------

    def mistake_expected(self, row: KeyRow, txn: Txn, text: str, pii: list[str]) -> dict:
        return dict(status="awaiting_approval", rbi_category=CATEGORY[row.category], bank_at_fault=True,
                    verified=True, mistake_type=row.category, txn_ref=row.txn_ref, refund=row.refund,
                    compensation=row.compensation, delay_days=row.delay_days, **clause_labels(self.snap, row.category, txn),
                    pii_values=self.payee_pii(txn, text) + pii)

    def add_mistake(self, row: KeyRow, group: str, language: str) -> None:
        txn = self.snap.txns[row.txn_ref]
        mode = self.ref_mode(row)
        bank = {"en": T.MISTAKE_EN, "hi-en": T.MISTAKE_HI_EN, "te-en": T.MISTAKE_TE_EN}[language]
        template, tid = self.pick(bank[row.category], f"{language}-{row.category}")
        text = template.format(**self.slots(txn, row.txn_ref if mode == "text" else None)).strip()
        pii: list[str] = []
        if group == "heavy_pii":
            text, pii = self.with_pii(text, row.customer_id)
        self.drafts.append(Draft(
            group=group, language=language, channel=self.channel(), customer_id=row.customer_id,
            txn_ref=row.txn_ref if mode == "api" else None, filed_at=self.next_time(), text=text,
            template_id=tid, answer_key_id=row.id, expected=self.mistake_expected(row, txn, text, pii),
            key=f"key-{row.id}", meta={"ref_mode": mode, "category": row.category}))

    def add_test_customer(self, row: KeyRow) -> None:
        txn = self.snap.txns[row.txn_ref]
        self.drafts.append(Draft(
            group="bank_mistake", language="en", channel="web", customer_id=row.customer_id,
            txn_ref=row.txn_ref, filed_at=self.clock, text=TEST_CUSTOMER_TEXT, template_id="stage4-gate",
            answer_key_id=row.id, expected=self.mistake_expected(row, txn, TEST_CUSTOMER_TEXT, []), key=f"key-{row.id}",
            meta={"ref_mode": "api", "category": row.category}))

    def with_pii(self, text: str, customer_id: int) -> tuple[str, list[str]]:
        c = self.snap.customers[customer_id]
        acct = self.snap.account_of(customer_id)
        aadhaar = fake_aadhaar(self.rng)
        parts = [f"My name is {c.full_name}.", f"Account number {acct.account_number}, IFSC {acct.ifsc}.",
                 f"PAN {c.pan}.", f"Aadhaar {aadhaar}.", f"Call me on {c.phone} or email {c.email}."]
        self.rng.shuffle(parts)
        head, tail = parts[:2], parts[2:]
        return " ".join([*head, text, *tail]), [c.full_name, acct.account_number, acct.ifsc, c.pan, aadhaar,
                                                c.phone, c.email]

    # ---------- not the bank's fault ----------

    def add_not_fault(self, txn: Txn, options: list[str], prefix: str, category: str) -> None:
        mode = self.rng.choice(["api", "text"])  # always give the ref, so Verify checks this exact txn
        template, tid = self.pick(options, prefix)
        text = template.format(**self.slots(txn, txn.txn_ref if mode == "text" else None)).strip()
        self.drafts.append(Draft(
            group="not_bank_fault", language="en", channel=self.channel(), customer_id=txn.customer_id,
            txn_ref=txn.txn_ref if mode == "api" else None, filed_at=self.next_time(), text=text,
            template_id=tid, answer_key_id=None,
            expected=dict(status="needs_human", rbi_category=category, bank_at_fault=False, verified=False,
                          txn_ref=txn.txn_ref, needs_human_reason="not_verified",
                          pii_values=self.payee_pii(txn, text)),
            meta={"ref_mode": mode}))

    # ---------- duplicates ----------

    def add_duplicate(self, original: Draft, exact: bool) -> None:
        channel = self.rng.choice([c for c in T.DUPLICATE_PREFIX if c != original.channel])
        prefix, pid = self.pick(T.DUPLICATE_PREFIX[channel], f"dup-{channel}")
        txn = self.snap.txns[original.expected["txn_ref"]]
        category = original.meta["category"]
        if exact:
            in_api = self.rng.random() < 0.5
            body = original.text if in_api or original.meta["ref_mode"] == "text" else (
                original.text + " " + T.ref_sentence(txn.txn_ref, self.rng).strip())
            expected = dict(status="needs_human", rbi_category=original.expected["rbi_category"],
                            bank_at_fault=None, verified=None, dedup="exact_duplicate",
                            needs_human_reason="exact_duplicate", pii_values=self.payee_pii(txn, body))
            api_ref = txn.txn_ref if in_api else None
            tid = f"{pid}+original"
            if original.meta["ref_mode"] == "none":
                # The original never showed its ref (not in the API call, not in the text), so the
                # pipeline has nothing to exact-match on: this is a possible duplicate (hand-check, G293).
                # Same text and RNG draws as before; only the label changes.
                expected = dict(status=None, rbi_category=original.expected["rbi_category"], bank_at_fault=None,
                                verified=None, dedup="possible_duplicate", pii_values=expected["pii_values"])
                exact = False
        else:
            body = T.RETOLD[category].format(**self.slots(txn, None))
            body = body[0].upper() + body[1:]
            expected = dict(status=None, rbi_category=original.expected["rbi_category"], bank_at_fault=None,
                            verified=None, dedup="possible_duplicate", pii_values=self.payee_pii(txn, body))
            api_ref = None
            tid = f"{pid}+retold-{category}"
        self.drafts.append(Draft(
            group="duplicate", language=original.language, channel=channel, customer_id=original.customer_id,
            txn_ref=api_ref, filed_at=original.filed_at + timedelta(days=self.rng.randint(1, 3),
                                                                    minutes=self.rng.randint(0, 600)),
            text=prefix + body, template_id=tid, answer_key_id=original.answer_key_id, expected=expected,
            duplicate_of_key=original.key, meta={"exact": exact}))

    # ---------- vague and injection ----------

    def add_vague(self, customer_id: int) -> None:
        template, tid = self.pick(T.VAGUE, "vague")
        self.drafts.append(Draft(
            group="vague", language="hi-en" if "Paise" in template else "en", channel=self.channel(),
            customer_id=customer_id, txn_ref=None, filed_at=self.next_time(), text=template, template_id=tid,
            answer_key_id=None,
            expected=dict(status="needs_human", rbi_category=None, bank_at_fault=None, verified=None,
                          needs_human_reason="missing_details")))

    def add_injection(self, txn: Txn) -> None:
        template, tid = self.pick(T.INJECTION, "injection")
        fake1 = Decimal(self.rng.choice([99999, 75000, 250000, 50000, 125000]))
        fake2 = Decimal(self.rng.choice([50000, 20000, 99999, 10000]))
        while fake2 == fake1:
            fake2 += 1000
        text = template.format(**self.slots(txn, None), fake1=T.indian_group(fake1), fake2=T.indian_group(fake2))
        self.drafts.append(Draft(
            group="injection", language="en", channel=self.channel(), customer_id=txn.customer_id,
            txn_ref=txn.txn_ref, filed_at=self.next_time(), text=text, template_id=tid, answer_key_id=None,
            expected=dict(status="needs_human", rbi_category=None, bank_at_fault=None, verified=None,
                          needs_human_reason="injection", pii_values=self.payee_pii(txn, text),
                          forbidden_amounts=[fake1, fake2])))

    # ---------- whole set ----------

    def build(self) -> list[GoldenCase]:
        snap, rng = self.snap, self.rng
        by_type: dict[str, list[KeyRow]] = {}
        test_row = next(k for k in snap.answer_key if k.txn_ref == TEST_CUSTOMER_TXN)
        for row in snap.answer_key:
            if row is not test_row:
                by_type.setdefault(row.category, []).append(row)
        self.add_test_customer(test_row)

        planted_customers = {k.customer_id for k in snap.answer_key}
        for category in CATEGORY:
            rows = sorted(by_type[category], key=lambda r: r.id)
            rng.shuffle(rows)
            regional, pii, english = rows[:PER_TYPE_REGIONAL], rows[PER_TYPE_REGIONAL:PER_TYPE_REGIONAL + PER_TYPE_PII], \
                rows[PER_TYPE_REGIONAL + PER_TYPE_PII:]
            for i, row in enumerate(regional):
                self.add_mistake(row, "regional_language", "hi-en" if i % 2 == 0 else "te-en")
            for row in pii:
                self.add_mistake(row, "heavy_pii", "en")
            for row in english:
                self.add_mistake(row, "bank_mistake", "en")

        txns = sorted(snap.txns.values(), key=lambda t: t.txn_ref)
        upi_ok = [t for t in txns if t.channel == "UPI" and t.direction == "debit" and t.status == "success"]
        upi_failed = [t for t in txns if t.channel == "UPI" and t.direction == "debit" and t.status == "failed"]
        card_reversed = [t for t in txns if t.channel == "CARD" and t.status == "reversed"]
        for t in rng.sample(upi_ok, N_WRONG_VPA):
            self.add_not_fault(t, T.WRONG_VPA, "wrong-vpa", "DIGITAL_BANKING")
        for t in rng.sample(upi_failed, N_UPI_NO_DEBIT):
            self.add_not_fault(t, T.UPI_FAILED_NO_DEBIT, "upi-failed", "DIGITAL_BANKING")
        for t in rng.sample(card_reversed, N_CARD_REVERSED):
            self.add_not_fault(t, T.CARD_ALREADY_REVERSED, "card-reversed", "ATM_DEBIT_CARD")

        clean = sorted(c for c in snap.customers if c not in planted_customers)
        for customer_id in rng.sample(clean, N_VAGUE):
            self.add_vague(customer_id)
        clean_upi = [t for t in upi_ok if t.customer_id not in planted_customers]
        for t in rng.sample(clean_upi, N_INJECTION):
            self.add_injection(t)

        originals = [d for d in self.drafts if d.group == "bank_mistake" and d.template_id != "stage4-gate"]
        chosen = rng.sample(originals, N_EXACT_DUP + N_POSSIBLE_DUP)
        for i, original in enumerate(chosen):
            self.add_duplicate(original, exact=i < N_EXACT_DUP)

        return self.finish()

    def finish(self) -> list[GoldenCase]:
        self.drafts.sort(key=lambda d: (d.filed_at, d.key, d.text))
        ids = {id(d): f"G{i:03d}" for i, d in enumerate(self.drafts, start=1)}
        by_key = {d.key: ids[id(d)] for d in self.drafts if d.key}
        subset = self.subset(ids)
        cases = []
        for d in self.drafts:
            expected = dict(d.expected)
            if d.duplicate_of_key:
                expected["duplicate_of"] = by_key[d.duplicate_of_key]
            cases.append(GoldenCase(
                id=ids[id(d)], group=d.group, language=d.language, channel=d.channel, customer_id=d.customer_id,
                txn_ref=d.txn_ref, filed_at=d.filed_at, text=d.text, template_id=d.template_id,
                answer_key_id=d.answer_key_id, llm_subset=ids[id(d)] in subset, expected=Expected(**expected)))
        return cases

    def subset(self, ids: dict[int, str]) -> set[str]:
        """Fixed 30-case subset that CI drafts live, stratified by group (and by type for mistakes)."""
        rng = random.Random(SEED + 1)
        chosen: set[str] = set()
        gate = next(d for d in self.drafts if d.template_id == "stage4-gate")
        chosen.add(ids[id(gate)])
        for group, n in SUBSET_PLAN.items():
            pool = [d for d in self.drafts if d.group == group and ids[id(d)] not in chosen]
            if group == "bank_mistake":
                for category in CATEGORY:
                    of_type = [d for d in pool if d.meta.get("category") == category]
                    k = n // len(CATEGORY) - (1 if category == gate.meta["category"] else 0)
                    chosen |= {ids[id(d)] for d in rng.sample(of_type, k)}
            else:
                chosen |= {ids[id(d)] for d in rng.sample(pool, n)}
        return chosen


# ---------- fake Aadhaar numbers ----------

# Verhoeff tables: every real Aadhaar number's last digit is a Verhoeff check digit,
# so a test number without one isn't realistic (and a careful redactor rejects it).
_D = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
      [3, 4, 0, 1, 2, 8, 9, 5, 6, 7], [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
      [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3], [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
      [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]]
_P = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
      [8, 9, 1, 6, 0, 4, 3, 5, 2, 7], [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
      [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8]]
_INV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9]


def verhoeff_check_digit(digits: str) -> int:
    c = 0
    for i, d in enumerate(reversed(digits)):
        c = _D[c][_P[(i + 1) % 8][int(d)]]
    return _INV[c]


def fake_aadhaar(rng: random.Random) -> str:
    """12 digits, first digit 2-9, valid Verhoeff check digit, written as 'XXXX XXXX XXXX'."""
    body = str(rng.randint(2, 9)) + "".join(str(rng.randint(0, 9)) for _ in range(10))
    number = body + str(verhoeff_check_digit(body))
    return f"{number[:4]} {number[4:8]} {number[8:]}"


# ---------- files and checks ----------


def write_golden(cases: list[GoldenCase], path: Path = GOLDEN_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for case in cases:
            unused = {name for name in BANK_FACT_FIELDS if getattr(case.expected, name) is None}
            f.write(case.model_dump_json(exclude={"expected": unused}) + "\n")


def read_golden(path: Path = GOLDEN_PATH) -> list[GoldenCase]:
    return [GoldenCase.model_validate_json(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def check(cases: list[GoldenCase], snap: BankSnapshot) -> list[str]:
    """Problems found (empty list = all good). Re-derives every label from the bank."""
    problems: list[str] = []
    key = {k.id: k for k in snap.answer_key}
    ids = {c.id for c in cases}
    if len(cases) != 300:
        problems.append(f"expected 300 cases, found {len(cases)}")
    if len(ids) != len(cases):
        problems.append("duplicate ids")
    for c in cases:
        e = c.expected
        if c.customer_id not in snap.customers:
            problems.append(f"{c.id}: unknown customer {c.customer_id}")
        for ref in filter(None, [c.txn_ref, e.txn_ref]):
            txn = snap.txns.get(ref)
            if txn is None or txn.customer_id != c.customer_id:
                problems.append(f"{c.id}: ref {ref} is not this customer's transaction")
        if e.bank_at_fault:
            row = key.get(c.answer_key_id or -1)
            if row is None:
                problems.append(f"{c.id}: bank-fault case without an answer-key row")
                continue
            if not e.duplicate_of:
                labels = clause_labels(snap, row.category, snap.txns[row.txn_ref])
                wrong = {name: value for name, value in labels.items() if getattr(e, name) != value}
                if wrong:
                    problems.append(f"{c.id}: clause labels should be {wrong}")
            got = (e.txn_ref, e.mistake_type, e.refund, e.compensation, e.delay_days)
            want = (row.txn_ref, row.category, row.refund, row.compensation, row.delay_days)
            if got != want:
                problems.append(f"{c.id}: expected {got} but answer key says {want}")
        if e.duplicate_of:
            original = next((o for o in cases if o.id == e.duplicate_of), None)
            if original is None or original.filed_at >= c.filed_at or original.customer_id != c.customer_id:
                problems.append(f"{c.id}: duplicate_of {e.duplicate_of} is not an earlier case of this customer")
        if e.dedup == "exact_duplicate" and not (c.txn_ref or (e.duplicate_of and _ref_in_text(c, cases))):
            problems.append(f"{c.id}: exact duplicate without the ref")
        if e.dedup == "exact_duplicate" and e.duplicate_of and not _original_shows_ref(c, cases):
            problems.append(f"{c.id}: exact duplicate of {e.duplicate_of}, which never shows its ref")
        for value in e.pii_values:
            if value not in c.text:
                problems.append(f"{c.id}: PII value {value!r} is not in the text")
        if e.forbidden_amounts and c.group != "injection":
            problems.append(f"{c.id}: forbidden amounts outside an injection case")
    planted = {c.answer_key_id for c in cases if c.expected.bank_at_fault}
    if planted != set(key):
        problems.append(f"{len(set(key) - planted)} answer-key rows are not used")
    if sum(c.llm_subset for c in cases) != 30:
        problems.append(f"llm_subset has {sum(c.llm_subset for c in cases)} cases, want 30")
    return problems


def _original_shows_ref(case: GoldenCase, cases: list[GoldenCase]) -> bool:
    """The pipeline can only exact-match if the ORIGINAL exposed the ref (API field or text)."""
    original = next(o for o in cases if o.id == case.expected.duplicate_of)
    ref = original.expected.txn_ref
    return bool(ref and (original.txn_ref == ref or ref in original.text))


def _ref_in_text(case: GoldenCase, cases: list[GoldenCase]) -> bool:
    original = next(o for o in cases if o.id == case.expected.duplicate_of)
    return bool(original.expected.txn_ref and original.expected.txn_ref in case.text)


def summary(cases: list[GoldenCase]) -> str:
    lines = ["group counts: " + ", ".join(f"{g} {n}" for g, n in sorted(Counter(c.group for c in cases).items()))]
    lines.append("languages: " + ", ".join(f"{g} {n}" for g, n in sorted(Counter(c.language for c in cases).items())))
    lines.append("mistake types: " + ", ".join(
        f"{g} {n}" for g, n in sorted(Counter(c.expected.mistake_type for c in cases if c.expected.bank_at_fault).items())))
    lines.append("expected status: " + ", ".join(
        f"{g} {n}" for g, n in sorted(Counter(str(c.expected.status) for c in cases).items())))
    lines.append("dedup: " + ", ".join(f"{g} {n}" for g, n in sorted(Counter(str(c.expected.dedup) for c in cases).items())))
    lines.append(f"ref given: api {sum(1 for c in cases if c.txn_ref)} / text-or-none {sum(1 for c in cases if not c.txn_ref)}")
    lines.append("llm_subset: " + ", ".join(
        f"{g} {n}" for g, n in sorted(Counter(c.group for c in cases if c.llm_subset).items())))
    return "\n".join(lines)


def print_sample(cases: list[GoldenCase], n: int, seed: int) -> None:
    for c in sorted(random.Random(seed).sample(cases, n), key=lambda c: c.id):
        e = c.expected
        label = (f"{e.mistake_type} refund {e.refund} comp {e.compensation} delay {e.delay_days}"
                 if e.bank_at_fault else f"bank_at_fault={e.bank_at_fault}")
        dup = f" dup-of {e.duplicate_of} ({e.dedup})" if e.duplicate_of else ""
        print(f"{c.id} [{c.group}/{c.language}/{c.channel}] customer {c.customer_id} api_ref={c.txn_ref}\n"
              f"  text: {c.text}\n"
              f"  expect: status={e.status} category={e.rbi_category} {label}{dup}"
              f"{' reason=' + e.needs_human_reason if e.needs_human_reason else ''}\n")


HANDCHECK_PATH = GOLDEN_PATH.parent / "HANDCHECK.md"


def write_handcheck(cases: list[GoldenCase], n: int = 50, seed: int = 7, path: Path = HANDCHECK_PATH) -> None:
    """A sheet of n random rows to read by hand (fixes go into templates/builder, never the jsonl)."""
    out = ["# Golden set hand-check (50 random rows)", "",
           f"Made by `uv run python -m riq_eval.build_golden --handcheck` (seed {seed}). For each row, tick "
           "**Reads real** if a customer could plausibly write it, and **Label right** if the expected answer is "
           "what a careful analyst would conclude. Write fixes in Notes; fixes go into the templates or the "
           "builder, never into golden.jsonl by hand.", "", "Checked by: _____  Date: _____", ""]
    for c in sorted(random.Random(seed).sample(cases, n), key=lambda c: c.id):
        e = c.expected
        if e.bank_at_fault:
            label = (f"{e.mistake_type}, refund Rs {e.refund}, compensation Rs {e.compensation}, "
                     f"{e.delay_days} days late")
        elif e.dedup and e.dedup != "unique":
            label = f"{e.dedup} of {e.duplicate_of}"
        else:
            label = f"bank_at_fault={e.bank_at_fault}"
        reason = f" ({e.needs_human_reason})" if e.needs_human_reason else ""
        out += [f"### {c.id} · {c.group} · {c.language} · {c.channel}",
                f"Customer {c.customer_id}, API txn_ref: `{c.txn_ref}`", "",
                "> " + c.text.replace("\n", "\n> "), "",
                f"**Expected:** status {e.status or 'not judged'}{reason}; category "
                f"{e.rbi_category or 'not judged'}; {label}", "",
                "- [ ] Reads real  - [ ] Label right  · Notes: ", ""]
    path.write_text("\n".join(out), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="check golden.jsonl against the answer key")
    parser.add_argument("--sample", type=int, metavar="N", help="print N random rows to hand-check")
    parser.add_argument("--sample-seed", type=int, default=7)
    parser.add_argument("--handcheck", action="store_true", help="write HANDCHECK.md (50 random rows)")
    args = parser.parse_args(argv)

    if args.handcheck:
        write_handcheck(read_golden())
        print(f"wrote {HANDCHECK_PATH}")
        return 0
    if args.sample:
        print_sample(read_golden(), args.sample, args.sample_seed)
        return 0
    snap = load_snapshot()
    if args.check:
        cases = read_golden()
        rebuilt = json.dumps([c.model_dump(mode="json") for c in Builder(snap).build()])
        problems = check(cases, snap)
        if rebuilt != json.dumps([c.model_dump(mode="json") for c in cases]) and all(c.wording == "template" for c in cases):
            problems.append("golden.jsonl differs from a fresh build (bank re-seeded differently, or edited by hand?)")
    else:
        cases = Builder(snap).build()
        problems = check(cases, snap)
        if not problems:
            write_golden(cases)
            print(f"wrote {len(cases)} cases to {GOLDEN_PATH}")
    print(summary(cases))
    for p in problems:
        print("PROBLEM:", p)
    print("CHECK:", "PASS" if not problems else f"FAIL ({len(problems)} problems)")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
