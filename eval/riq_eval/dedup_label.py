"""Blind terminal labeller for the de-dup pairs.

    uv run python -m riq_eval.dedup_label              # label what's left (resumes)
    uv run python -m riq_eval.dedup_label --relabel P042

For each pair, answer: are these two complaints about the SAME incident (one
customer re-filing the same problem)?
    d = duplicate   n = not a duplicate   u = unsure   s = skip for now   q = quit

You never see the builder's intended label, the similarity score or the pair's
source. Pairs come in a fixed shuffled order. Every answer is appended to
pairs_labelled.csv straight away, and the latest answer for a pair wins.
"""

from __future__ import annotations

import argparse
import csv
import random
import sys
import textwrap
from datetime import datetime, timezone
from pathlib import Path

from riq_eval.dedup_pairs import DEDUP_DIR, Pair, read_pairs

LABELS_PATH = DEDUP_DIR / "pairs_labelled.csv"
ANSWERS = {"d": "dup", "n": "not_dup", "u": "unsure"}
FIELDS = ["pair_id", "label", "labelled_at"]


def read_labels(path: Path = LABELS_PATH) -> dict[str, str]:
    """pair_id -> latest label."""
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as f:
        return {row["pair_id"]: row["label"] for row in csv.DictReader(f)}


def append_label(pair_id: str, label: str, path: Path = LABELS_PATH) -> None:
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            writer.writeheader()
        writer.writerow({"pair_id": pair_id, "label": label,
                         "labelled_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})


def label_order(pairs: list[Pair], seed: int = 11) -> list[Pair]:
    order = sorted(pairs, key=lambda p: p.id)
    random.Random(seed).shuffle(order)
    return order


def show(pair: Pair, n: int, total: int) -> str:
    wrap = lambda t: "\n".join(textwrap.fill(line, 100, initial_indent="  ", subsequent_indent="  ")  # noqa: E731
                               for line in t.splitlines() if line.strip())
    return f"\n=== {n}/{total}  ({pair.id}) ===\n\nComplaint A:\n{wrap(pair.a)}\n\nComplaint B:\n{wrap(pair.b)}\n"


def run(pairs: list[Pair], todo: list[Pair], ask=input, out=print, path: Path = LABELS_PATH) -> int:
    """Label `todo`; returns how many answers were saved."""
    saved = 0
    for n, pair in enumerate(todo, start=1):
        out(show(pair, n, len(todo)))
        while True:
            key = ask("Same incident? [d]up / [n]ot / [u]nsure / [s]kip / [q]uit: ").strip().lower()
            if key == "q":
                return saved
            if key == "s":
                break
            if key in ANSWERS:
                append_label(pair.id, ANSWERS[key], path)
                saved += 1
                break
    return saved


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--relabel", nargs="+", metavar="PAIR_ID", help="label these pairs again")
    args = parser.parse_args(argv)
    pairs = read_pairs()
    done = read_labels()
    if args.relabel:
        wanted = set(args.relabel)
        todo = [p for p in pairs if p.id in wanted]
    else:
        todo = [p for p in label_order(pairs) if p.id not in done]
    print(f"{len(done)}/{len(pairs)} labelled; {len(todo)} to go. Press q any time; progress is saved.")
    saved = run(pairs, todo)
    print(f"\nSaved {saved} answers. {len(read_labels())}/{len(pairs)} labelled.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
