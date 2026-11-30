"""Build 200 complaint pairs for tuning duplicate detection (Stage 5, Session 3).

    uv run python -m riq_eval.dedup_pairs      # write eval/dedup/pairs.jsonl (needs db + ml-service)

The threshold being tuned is the "possible duplicate" rule in
riq_pipeline/dedup.py: same customer, within DEDUP_WINDOW_DAYS, embedding cosine
>= DEDUP_SIM_THRESHOLD. Exact duplicates (same txn ref) never reach it, so no
pair here shows a txn ref.

  * 75 synthetic positives: one planted mistake, told twice (another template,
    another channel, sometimes another language).
  * 75 synthetic hard negatives: the same customer complaining about two
    different transactions (often the same mistake type), or about a planted
    mistake and a payment to a wrong UPI ID.
  * 50 real CFPB pairs: same company, same 5-digit ZIP, same product, filed
    within 7 days, different text. Picked across similarity bands so the
    labels cover easy and hard cases. Whether each is the same incident is
    for the human labeller to decide.

`generator_label` is what the builder intended (None for CFPB). The labeller
never shows it; tune.py reports how often the human agreed with it.
"""

from __future__ import annotations

import os
import random
import sys
from collections import Counter
from itertools import combinations
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from riq_eval import templates as T
from riq_eval.bank_snapshot import BankSnapshot, KeyRow, database_url, load_snapshot
from riq_eval.build_golden import Builder

SEED = 42
DEDUP_DIR = Path(__file__).resolve().parents[1] / "dedup"
PAIRS_PATH = DEDUP_DIR / "pairs.jsonl"
N_POSITIVE, N_NEGATIVE, N_CFPB = 75, 75, 50
CFPB_CANDIDATES = 1500
HOST_ML_SERVICE_URL = "http://127.0.0.1:8002"
# (low, high, how many) cosine bands for the CFPB pairs
CFPB_BANDS = [(0.85, 1.01, 15), (0.70, 0.85, 15), (0.55, 0.70, 12), (-1.0, 0.55, 8)]

Kind = Literal["same_issue_retold", "same_issue_other_language", "same_customer_same_type",
               "same_customer_other_type", "mistake_vs_wrong_upi_id", "cfpb_same_company_zip"]


class Pair(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^P\d{3}$")
    source: Literal["synthetic", "cfpb"]
    kind: Kind
    a: str
    b: str
    generator_label: bool | None
    meta: dict = Field(default_factory=dict)


# ---------- synthetic pairs ----------


class PairBuilder(Builder):
    """Reuses the golden-set slot filling; texts never include the txn ref."""

    def told(self, row: KeyRow, language: str = "en", avoid: str | None = None) -> tuple[str, str]:
        bank = {"en": T.MISTAKE_EN, "hi-en": T.MISTAKE_HI_EN, "te-en": T.MISTAKE_TE_EN}[language]
        options = [t for t in bank[row.category] if t != avoid] or bank[row.category]
        template = self.rng.choice(options)
        return template, template.format(**self.slots(self.snap.txns[row.txn_ref], None)).strip()

    def retold(self, row: KeyRow, first_template: str) -> tuple[str, Kind]:
        roll = self.rng.random()
        if roll < 0.25:
            language = self.rng.choice(["hi-en", "te-en"])
            return self.told(row, language)[1], "same_issue_other_language"
        if roll < 0.55:
            body = T.RETOLD[row.category].format(**self.slots(self.snap.txns[row.txn_ref], None))
            body = body[0].upper() + body[1:]
        else:
            body = self.told(row, "en", avoid=first_template)[1]
        channel = self.rng.choice(list(T.DUPLICATE_PREFIX))
        prefix = self.rng.choice(T.DUPLICATE_PREFIX[channel]) if self.rng.random() < 0.6 else ""
        return prefix + body, "same_issue_retold"

    def positives(self, n: int) -> list[dict]:
        out = []
        for row in self.rng.sample(sorted(self.snap.answer_key, key=lambda r: r.id), n):
            template, a = self.told(row)
            b, kind = self.retold(row, template)
            out.append(dict(kind=kind, a=a, b=b, generator_label=True,
                            meta={"customer_id": row.customer_id, "answer_key_ids": [row.id, row.id]}))
        return out

    def negatives(self, n: int) -> list[dict]:
        by_customer: dict[int, list[KeyRow]] = {}
        for row in sorted(self.snap.answer_key, key=lambda r: r.id):
            by_customer.setdefault(row.customer_id, []).append(row)
        same_customer = [pair for rows in by_customer.values() for pair in combinations(rows, 2)]
        self.rng.shuffle(same_customer)
        out = []
        for r1, r2 in same_customer[: n * 3 // 4]:
            kind: Kind = "same_customer_same_type" if r1.category == r2.category else "same_customer_other_type"
            out.append(dict(kind=kind, a=self.told(r1)[1], b=self.told(r2)[1], generator_label=False,
                            meta={"customer_id": r1.customer_id, "answer_key_ids": [r1.id, r2.id]}))
        planted_refs = {k.txn_ref for k in self.snap.answer_key}
        wrong_upi = {}
        for t in sorted(self.snap.txns.values(), key=lambda t: t.txn_ref):
            if (t.channel == "UPI" and t.direction == "debit" and t.status == "success"
                    and t.txn_ref not in planted_refs):
                wrong_upi.setdefault(t.customer_id, []).append(t)
        rows = [r for r in sorted(self.snap.answer_key, key=lambda r: r.id) if r.customer_id in wrong_upi]
        self.rng.shuffle(rows)
        for row in rows[: n - len(out)]:
            t = self.rng.choice(wrong_upi[row.customer_id])
            other = self.rng.choice(T.WRONG_VPA).format(**self.slots(t, None))
            out.append(dict(kind="mistake_vs_wrong_upi_id", a=self.told(row)[1], b=other, generator_label=False,
                            meta={"customer_id": row.customer_id, "answer_key_ids": [row.id],
                                  "other_txn": t.txn_ref}))
        return out


# ---------- CFPB pairs ----------


def cfpb_candidates(limit: int = CFPB_CANDIDATES) -> list[tuple[int, int, str, str, str]]:
    """(id_a, id_b, company, text_a, text_b) for same company + ZIP + product within 7 days."""
    import psycopg

    sql = """
        WITH c AS (
            SELECT complaint_id, company, zip_code, product, date_received, consumer_complaint_narrative AS text
            FROM cfpb_complaints WHERE zip_code ~ '^[0-9]{5}$')
        SELECT a.complaint_id, b.complaint_id, a.company, a.text, b.text
        FROM c a JOIN c b ON a.company = b.company AND a.zip_code = b.zip_code AND a.product = b.product
             AND a.complaint_id < b.complaint_id AND abs(a.date_received - b.date_received) <= 7
             AND md5(a.text) <> md5(b.text)
        ORDER BY md5(a.complaint_id::text || '-' || b.complaint_id::text)
        LIMIT %s"""
    with psycopg.connect(database_url()) as conn, conn.cursor() as cur:
        cur.execute(sql, (limit,))
        return list(cur.fetchall())


def embed_redacted(texts: list[str], batch: int = 64) -> list[list[float]]:
    """Redact, then embed with ml-service: the same input the pipeline's dedup step sees."""
    from riq_pipeline.ml_client import MLClient
    from riq_pipeline.redact import redact

    # Runs on the host: compose sets ML_SERVICE_URL only inside containers.
    ml = MLClient(os.environ.get("ML_SERVICE_URL") or HOST_ML_SERVICE_URL, timeout_s=120.0)
    redacted = [redact(t).text for t in texts]
    vectors: list[list[float]] = []
    for i in range(0, len(redacted), batch):
        vectors += ml.embed(redacted[i:i + batch])
    ml.close()
    return vectors


def pick_cfpb(rng: random.Random) -> list[dict]:
    from riq_pipeline.dedup import cosine

    rows = cfpb_candidates()
    texts = sorted({t for r in rows for t in (r[3], r[4])})
    vec = dict(zip(texts, embed_redacted(texts)))
    scored = [(cosine(vec[r[3]], vec[r[4]]), r) for r in rows]
    picked: list[dict] = []
    used: set[int] = set()
    for low, high, n in CFPB_BANDS:
        band = [(s, r) for s, r in scored if low <= s < high and not {r[0], r[1]} & used]
        for _score, r in rng.sample(band, min(n, len(band))):
            used |= {r[0], r[1]}
            picked.append(dict(kind="cfpb_same_company_zip", a=r[3], b=r[4], generator_label=None,
                               meta={"complaint_ids": [r[0], r[1]], "company": r[2],
                                     "band": f"{max(low, 0):.2f}-{min(high, 1):.2f}"}))
    if len(picked) < N_CFPB:  # a thin band: top up from any band
        rest = [(s, r) for s, r in scored if not {r[0], r[1]} & used]
        for _score, r in rng.sample(rest, N_CFPB - len(picked)):
            used |= {r[0], r[1]}
            picked.append(dict(kind="cfpb_same_company_zip", a=r[3], b=r[4], generator_label=None,
                               meta={"complaint_ids": [r[0], r[1]], "company": r[2], "band": "top-up"}))
    return picked


# ---------- whole set ----------


def build_pairs(snap: BankSnapshot, cfpb: list[dict], seed: int = SEED) -> list[Pair]:
    b = PairBuilder(snap, seed)
    synthetic = [p | {"source": "synthetic"} for p in b.positives(N_POSITIVE) + b.negatives(N_NEGATIVE)]
    items = synthetic + [p | {"source": "cfpb"} for p in cfpb]
    rng = random.Random(seed + 2)
    pairs = []
    for i, item in enumerate(items, start=1):
        if rng.random() < 0.5:  # so "a" isn't always the first-filed complaint
            item = item | {"a": item["b"], "b": item["a"]}
        pairs.append(Pair(id=f"P{i:03d}", **item))
    return pairs


def write_pairs(pairs: list[Pair], path: Path = PAIRS_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(p.model_dump_json() + "\n" for p in pairs), encoding="utf-8")


def read_pairs(path: Path = PAIRS_PATH) -> list[Pair]:
    return [Pair.model_validate_json(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def main() -> int:
    snap = load_snapshot()
    pairs = build_pairs(snap, pick_cfpb(random.Random(SEED + 3)))
    write_pairs(pairs)
    print(f"wrote {len(pairs)} pairs to {PAIRS_PATH}")
    print("by kind:", dict(sorted(Counter(p.kind for p in pairs).items())))
    print("CFPB bands:", dict(sorted(Counter(p.meta.get("band") for p in pairs if p.source == "cfpb").items())))
    return 0 if len(pairs) == N_POSITIVE + N_NEGATIVE + N_CFPB else 1


if __name__ == "__main__":
    sys.exit(main())
