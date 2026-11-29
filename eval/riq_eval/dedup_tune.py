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
from pathlib import Path

from riq_eval.dedup_label import read_labels
from riq_eval.dedup_pairs import DEDUP_DIR, Pair, embed_redacted, read_pairs

TARGET_PRECISION = 0.90
THRESHOLDS = [round(0.50 + i / 100, 2) for i in range(50)]
BOOTSTRAP = 2000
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


def _fmt(x: float | None) -> str:
    return "-" if x is None else f"{x:.3f}"


def report(pairs: list[Pair], labels: dict[str, str], scores: dict[str, float]) -> tuple[str, dict]:
    used = [p for p in pairs if labels.get(p.id) in ("dup", "not_dup")]
    scored = [(scores[p.id], labels[p.id] == "dup") for p in used]
    points = sweep(scored)
    best = choose(points)
    ci = bootstrap_precision(scored, best.threshold) if best else None
    agreed, compared = agreement(pairs, labels)
    counts = Counter(labels.get(p.id, "unlabelled") for p in pairs)

    lines = ["# De-dup threshold tuning", "",
             f"Pairs: {len(pairs)} · labelled dup {counts['dup']}, not dup {counts['not_dup']}, "
             f"unsure {counts['unsure']} (left out), unlabelled {counts['unlabelled']}.",
             f"Human vs builder's intended label (synthetic pairs): {agreed}/{compared} agree.", ""]
    if best:
        lines += [f"**Chosen threshold: {best.threshold:.2f}**, the lowest with precision ≥ {TARGET_PRECISION:.2f}. "
                  f"Precision {_fmt(best.precision)} (bootstrap 95% CI {_fmt(ci[0]) if ci else '-'}–"
                  f"{_fmt(ci[1]) if ci else '-'}), recall {_fmt(best.recall)} "
                  f"(TP {best.tp}, FP {best.fp}, FN {best.fn}, TN {best.tn}).", ""]
    else:
        lines += [f"**No threshold reaches precision {TARGET_PRECISION:.2f}.** Keep the provisional value and "
                  "look at the false positives below.", ""]
    lines += ["Caveat: chosen and measured on the same pairs, so these numbers are optimistic.", "",
              "| threshold | precision | recall | TP | FP | FN | TN |", "|---|---|---|---|---|---|---|"]
    lines += [f"| {p.threshold:.2f} | {_fmt(p.precision)} | {_fmt(p.recall)} | {p.tp} | {p.fp} | {p.fn} | {p.tn} |"
              for p in points if round(p.threshold * 100) % 5 == 0 or (best and p.threshold == best.threshold)]
    if best:
        by_kind: dict[str, Counter] = {}
        for p in used:
            dup, flagged = labels[p.id] == "dup", scores[p.id] >= best.threshold
            outcome = "TP" if dup and flagged else "FP" if flagged else "FN" if dup else "TN"
            by_kind.setdefault(p.kind, Counter())[outcome] += 1
        lines += ["", f"At {best.threshold:.2f}, by pair kind:", "", "| kind | TP | FP | FN | TN |", "|---|---|---|---|---|"]
        lines += [f"| {k} | {c['TP']} | {c['FP']} | {c['FN']} | {c['TN']} |" for k, c in sorted(by_kind.items())]
        mistakes = sorted((p for p in used if (scores[p.id] >= best.threshold) != (labels[p.id] == "dup")),
                          key=lambda p: -scores[p.id])
        lines += ["", "Errors at the chosen threshold (closest calls first):", ""]
        lines += [f"- {p.id} {p.kind} cosine {scores[p.id]:.3f}, labelled {labels[p.id]}" for p in mistakes[:20]]
    data = {"target_precision": TARGET_PRECISION, "chosen": asdict(best) if best else None,
            "precision": best.precision if best else None, "recall": best.recall if best else None,
            "precision_ci95": ci, "agreement": [agreed, compared], "label_counts": dict(counts),
            "scores": scores}
    return "\n".join(lines) + "\n", data


def main() -> int:
    pairs = read_pairs()
    labels = read_labels()
    if not labels:
        print("No labels yet: run `uv run python -m riq_eval.dedup_label` first.")
        return 1
    md, data = report(pairs, labels, score_pairs(pairs))
    REPORT_MD.write_text(md, encoding="utf-8")
    REPORT_JSON.write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(md)
    return 0 if data["chosen"] else 1


if __name__ == "__main__":
    sys.exit(main())
