"""Choose DEDUP_SIM_THRESHOLD from the hand-labelled pairs.

    uv run python -m riq_eval.dedup_tune      # needs ml-service; writes eval/dedup/tune_report.md + .json

Each pair is redacted and embedded exactly as the pipeline's dedup step does
it (riq_pipeline.redact, then ml-service /embed), and scored with
riq_pipeline.dedup.cosine. Thresholds 0.50-0.99 are swept. The chosen value is
the LOWEST threshold whose precision is >= TARGET_PRECISION (so recall is as
high as it can be without too many false "possible duplicate" flags).
"Unsure" labels are left out. Precision gets a bootstrap 95% interval,
because 200 pairs is a small sample.

Caveat, printed in the report: the threshold is chosen and measured on the
same pairs, so the numbers are optimistic. The golden-set scorecard
(Session 4) gives a second, independent check.
"""

from __future__ import annotations

import json
import random
import sys
from collections import Counter
from dataclasses import asdict, dataclass

from riq_eval.dedup_label import read_labels
from riq_eval.dedup_pairs import DEDUP_DIR, Pair, embed_redacted, read_pairs

TARGET_PRECISION = 0.90
THRESHOLDS = [round(0.50 + i / 100, 2) for i in range(50)]
BOOTSTRAP = 2000
SPLIT_SEED = 2026
PIPELINE_THRESHOLD = 0.81  # DEDUP_SIM_THRESHOLD in riq_pipeline/dedup.py
REPORT_MD = DEDUP_DIR / "tune_report.md"
REPORT_JSON = DEDUP_DIR / "tune_report.json"


@dataclass(frozen=True)
class Point:
    threshold: float
    tp: int
    fp: int
    fn: int
    tn: int

    @property
    def precision(self) -> float | None:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else None

    @property
    def recall(self) -> float | None:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else None


def confusion(scored: list[tuple[float, bool]], threshold: float) -> Point:
    tp = sum(1 for s, y in scored if s >= threshold and y)
    fp = sum(1 for s, y in scored if s >= threshold and not y)
    fn = sum(1 for s, y in scored if s < threshold and y)
    return Point(threshold, tp, fp, fn, len(scored) - tp - fp - fn)


def sweep(scored: list[tuple[float, bool]], thresholds: list[float] = THRESHOLDS) -> list[Point]:
    return [confusion(scored, t) for t in thresholds]


def choose(points: list[Point], target: float = TARGET_PRECISION) -> Point | None:
    """Lowest threshold meeting the precision target, with at least one true positive."""
    ok = [p for p in points if p.precision is not None and p.precision >= target and p.tp > 0]
    return min(ok, key=lambda p: p.threshold, default=None)


def bootstrap_precision(scored: list[tuple[float, bool]], threshold: float, n: int = BOOTSTRAP,
                        seed: int = 42) -> tuple[float, float] | None:
    rng = random.Random(seed)
    values = []
    for _ in range(n):
        sample = [scored[rng.randrange(len(scored))] for _ in scored]
        p = confusion(sample, threshold).precision
        if p is not None:
            values.append(p)
    if not values:
        return None
    values.sort()
    return values[int(0.025 * len(values))], values[int(0.975 * len(values)) - 1]


def agreement(pairs: list[Pair], labels: dict[str, str]) -> tuple[int, int]:
    """(agreed, compared) between the human and the builder's intended label (synthetic pairs only)."""
    compared = [(p, labels[p.id]) for p in pairs
                if p.generator_label is not None and labels.get(p.id) in ("dup", "not_dup")]
    agreed = sum(1 for p, lab in compared if (lab == "dup") == p.generator_label)
    return agreed, len(compared)


def score_pairs(pairs: list[Pair]) -> dict[str, float]:
    from riq_pipeline.dedup import cosine

    texts = sorted({t for p in pairs for t in (p.a, p.b)})
    vec = dict(zip(texts, embed_redacted(texts)))
    return {p.id: round(cosine(vec[p.a], vec[p.b]), 4) for p in pairs}


def fact_pairs(pairs: list[Pair]) -> dict[str, bool]:
    """The hybrid rule's second half, on the RAW texts (the gateway extracts before redaction)."""
    from riq_pipeline.dedup_facts import extract_facts, facts_match

    return {p.id: facts_match(extract_facts(p.a), extract_facts(p.b)) for p in pairs}


FACTS_SCORE = 1.01  # a fact match flags at any threshold: cosine >= t OR facts  <=>  effective score >= t


def hybrid_scores(scores: dict[str, float], facts: dict[str, bool]) -> dict[str, float]:
    return {pid: FACTS_SCORE if facts.get(pid) else s for pid, s in scores.items()}


def split_halves(pairs: list[Pair], seed: int = SPLIT_SEED) -> tuple[list[Pair], list[Pair]]:
    """Fixed 50/50 split, stratified by pair kind so both halves see every kind."""
    rng = random.Random(seed)
    a: list[Pair] = []
    b: list[Pair] = []
    by_kind: dict[str, list[Pair]] = {}
    for p in sorted(pairs, key=lambda p: p.id):
        by_kind.setdefault(p.kind, []).append(p)
    for kind in sorted(by_kind):
        group = by_kind[kind]
        rng.shuffle(group)
        for p in group:  # alternate across kinds, so odd-sized kinds don't all tip the same half
            (a if len(a) <= len(b) else b).append(p)
    return a, b


def _fmt(x: float | None) -> str:
    return "-" if x is None else f"{x:.3f}"


def _row(name: str, pt: Point | None, ci: tuple[float, float] | None = None) -> str:
    if pt is None:
        return f"| {name} | none reaches {TARGET_PRECISION:.2f} | - | - | - |"
    ci_txt = f" ({_fmt(ci[0])}–{_fmt(ci[1])})" if ci else ""
    return (f"| {name} | {pt.threshold:.2f} | {_fmt(pt.precision)}{ci_txt} | {_fmt(pt.recall)} | "
            f"{pt.tp} / {pt.fp} / {pt.fn} / {pt.tn} |")


def held_out(used: list[Pair], labels: dict[str, str], scores: dict[str, float]) -> list[dict]:
    """Choose the threshold on one half, measure on the other (both directions)."""
    half_a, half_b = split_halves(used)
    out = []
    for name, tune_half, test_half in (("A→B", half_a, half_b), ("B→A", half_b, half_a)):
        tuned = [(scores[p.id], labels[p.id] == "dup") for p in tune_half]
        tested = [(scores[p.id], labels[p.id] == "dup") for p in test_half]
        best = choose(sweep(tuned))
        pt = confusion(tested, best.threshold) if best else None
        out.append({"direction": name, "tune_n": len(tuned), "test_n": len(tested),
                    "threshold": best.threshold if best else None, "test": asdict(pt) if pt else None,
                    "precision": pt.precision if pt else None, "recall": pt.recall if pt else None,
                    "precision_ci95": bootstrap_precision(tested, best.threshold) if best else None})
    return out


def report(pairs: list[Pair], labels: dict[str, str], scores: dict[str, float],
           facts: dict[str, bool] | None = None) -> tuple[str, dict]:
    facts = facts or {}
    used = [p for p in pairs if labels.get(p.id) in ("dup", "not_dup")]
    hyb = hybrid_scores(scores, facts)
    y = {p.id: labels[p.id] == "dup" for p in used}
    cos_scored = [(scores[p.id], y[p.id]) for p in used]
    hyb_scored = [(hyb[p.id], y[p.id]) for p in used]

    cos_points, hyb_points = sweep(cos_scored), sweep(hyb_scored)
    best, hyb_best = choose(cos_points), choose(hyb_points)
    ci = bootstrap_precision(cos_scored, best.threshold) if best else None
    pipeline_t = PIPELINE_THRESHOLD
    cos_at, hyb_at = confusion(cos_scored, pipeline_t), confusion(hyb_scored, pipeline_t)
    facts_only = confusion([(FACTS_SCORE if facts.get(p.id) else 0.0, y[p.id]) for p in used], 1.0)
    split_cos, split_hyb = held_out(used, labels, scores), held_out(used, labels, hyb)
    agreed, compared = agreement(pairs, labels)
    counts = Counter(labels.get(p.id, "unlabelled") for p in pairs)

    lines = ["# De-dup tuning: cosine and hybrid", "",
             f"Pairs: {len(pairs)} · labelled dup {counts['dup']}, not dup {counts['not_dup']}, "
             f"unsure {counts['unsure']} (left out), unlabelled {counts['unlabelled']}.",
             f"Human vs builder's intended label (synthetic pairs): {agreed}/{compared} agree.", "",
             "**Hybrid rule** (pipeline): flag when cosine ≥ threshold **OR** the regex facts match "
             "(same amount + identifier, and same date unless one complaint has none).", ""]
    if best:
        lines += [f"**Chosen threshold: {best.threshold:.2f}** (cosine only), the lowest with precision ≥ "
                  f"{TARGET_PRECISION:.2f}. Precision {_fmt(best.precision)} (bootstrap 95% CI "
                  f"{_fmt(ci[0]) if ci else '-'}–{_fmt(ci[1]) if ci else '-'}), recall {_fmt(best.recall)}.", ""]
    else:
        lines += [f"**No cosine threshold reaches precision {TARGET_PRECISION:.2f}.**", ""]
    lines += ["## All 200 pairs (chosen and measured on the same pairs: optimistic)", "",
              "| rule | threshold | precision (95% CI) | recall | TP / FP / FN / TN |", "|---|---|---|---|---|",
              _row(f"cosine only, pipeline {pipeline_t:.2f}", cos_at,
                   bootstrap_precision(cos_scored, pipeline_t)),
              _row("facts only", facts_only, bootstrap_precision(
                  [(FACTS_SCORE if facts.get(p.id) else 0.0, y[p.id]) for p in used], 1.0)).replace(
                  "| 1.00 |", "| - |"),
              _row(f"**hybrid, pipeline {pipeline_t:.2f}**", hyb_at, bootstrap_precision(hyb_scored, pipeline_t)),
              _row("hybrid, threshold re-chosen", hyb_best,
                   bootstrap_precision(hyb_scored, hyb_best.threshold) if hyb_best else None), "",
              f"## Held-out: fixed 50/50 split (seed {SPLIT_SEED}, stratified by kind)", "",
              "The threshold is chosen on one half (lowest with precision ≥ 0.90) and measured on the other, "
              "in both directions. These are the honest numbers.", "",
              "| rule | direction | chosen on tune half | held-out precision (95% CI) | held-out recall | "
              "TP / FP / FN / TN |", "|---|---|---|---|---|---|"]
    for rule, rows in (("cosine only", split_cos), ("hybrid", split_hyb)):
        for r in rows:
            pt = None if r["test"] is None else Point(**r["test"])
            row = _row(f"{rule} | {r['direction']}", pt, r["precision_ci95"])
            lines.append(row)
    lines += ["", "## Sweep", "", "| threshold | cosine precision | cosine recall | hybrid precision | hybrid recall |",
              "|---|---|---|---|---|"]
    lines += [f"| {c.threshold:.2f} | {_fmt(c.precision)} | {_fmt(c.recall)} | {_fmt(h.precision)} | {_fmt(h.recall)} |"
              for c, h in zip(cos_points, hyb_points)
              if round(c.threshold * 100) % 5 == 0 or c.threshold == pipeline_t]
    by_kind: dict[str, Counter] = {}
    for p in used:
        flagged = hyb[p.id] >= pipeline_t
        outcome = "TP" if y[p.id] and flagged else "FP" if flagged else "FN" if y[p.id] else "TN"
        by_kind.setdefault(p.kind, Counter())[outcome] += 1
        if facts.get(p.id):
            by_kind[p.kind]["facts"] += 1
    lines += ["", f"## Hybrid at {pipeline_t:.2f}, by pair kind", "",
              "| kind | TP | FP | FN | TN | fact matches |", "|---|---|---|---|---|---|"]
    lines += [f"| {k} | {c['TP']} | {c['FP']} | {c['FN']} | {c['TN']} | {c['facts']} |"
              for k, c in sorted(by_kind.items())]
    mistakes = sorted((p for p in used if (hyb[p.id] >= pipeline_t) != y[p.id]), key=lambda p: -scores[p.id])
    lines += ["", f"## Hybrid errors at {pipeline_t:.2f} (closest calls first)", ""]
    lines += [f"- {p.id} {p.kind} cosine {scores[p.id]:.3f}, facts {'match' if facts.get(p.id) else 'no match'}, "
              f"labelled {labels[p.id]}" for p in mistakes[:25]]
    data = {"target_precision": TARGET_PRECISION, "chosen": asdict(best) if best else None,
            "precision": best.precision if best else None, "recall": best.recall if best else None,
            "precision_ci95": ci, "agreement": [agreed, compared], "label_counts": dict(counts),
            "hybrid": {"pipeline_threshold": pipeline_t, "at_pipeline": asdict(hyb_at),
                       "precision": hyb_at.precision, "recall": hyb_at.recall,
                       "rechosen": asdict(hyb_best) if hyb_best else None,
                       "facts_only": asdict(facts_only), "cosine_at_pipeline": asdict(cos_at)},
            "held_out": {"seed": SPLIT_SEED, "cosine": split_cos, "hybrid": split_hyb},
            "scores": scores, "facts": facts}
    return "\n".join(lines) + "\n", data


def main() -> int:
    pairs = read_pairs()
    labels = read_labels()
    if not labels:
        print("No labels yet: run `uv run python -m riq_eval.dedup_label` first.")
        return 1
    md, data = report(pairs, labels, score_pairs(pairs), fact_pairs(pairs))
    REPORT_MD.write_text(md, encoding="utf-8")
    REPORT_JSON.write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(md)
    return 0 if data["chosen"] else 1


if __name__ == "__main__":
    sys.exit(main())
