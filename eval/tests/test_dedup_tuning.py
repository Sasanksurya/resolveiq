from __future__ import annotations

from collections import Counter

import pytest
from riq_eval import dedup_label as L
from riq_eval import dedup_tune as tune
from riq_eval.dedup_pairs import Pair, read_pairs

# ---------------------------------------------------------------- the committed pairs


@pytest.fixture(scope="module")
def pairs() -> list[Pair]:
    return read_pairs()


def test_pair_set_has_the_planned_mix(pairs) -> None:
    assert len(pairs) == 200 and len({p.id for p in pairs}) == 200
    assert Counter(p.source for p in pairs) == {"synthetic": 150, "cfpb": 50}
    assert Counter(p.generator_label for p in pairs) == {True: 75, False: 75, None: 50}


def test_no_pair_shows_a_txn_ref(pairs) -> None:
    """A shared ref makes an exact duplicate, which never reaches the similarity threshold."""
    from riq_pipeline.signals import find_txn_refs

    for p in pairs:
        if p.source == "synthetic":
            assert not find_txn_refs(p.a) and not find_txn_refs(p.b), p.id


def test_pairs_are_two_different_texts(pairs) -> None:
    assert all(p.a.strip() != p.b.strip() for p in pairs)


# ---------------------------------------------------------------- labeller


def _pair(i: int) -> Pair:
    return Pair(id=f"P{i:03d}", source="synthetic", kind="same_issue_retold", a=f"a{i}", b=f"b{i}",
                generator_label=True)


def test_labeller_saves_answers_skips_and_quits(tmp_path) -> None:
    path = tmp_path / "labels.csv"
    todo = [_pair(1), _pair(2), _pair(3), _pair(4)]
    answers = iter(["x", "d", "s", "n", "q"])  # bad key is asked again; P002 skipped; quit at P004
    saved = L.run(todo, todo, ask=lambda _: next(answers), out=lambda _: None, path=path)
    assert saved == 2
    assert L.read_labels(path) == {"P001": "dup", "P003": "not_dup"}


def test_latest_label_wins(tmp_path) -> None:
    path = tmp_path / "labels.csv"
    L.append_label("P001", "dup", path)
    L.append_label("P001", "unsure", path)
    assert L.read_labels(path) == {"P001": "unsure"}


def test_label_order_is_fixed_and_hides_nothing_but_order(pairs) -> None:
    assert [p.id for p in L.label_order(pairs)] == [p.id for p in L.label_order(pairs)]
    shown = L.show(pairs[0], 1, 200)
    assert "generator" not in shown and "cosine" not in shown and pairs[0].source not in shown


# ---------------------------------------------------------------- tuning maths

SCORED = [(0.95, True), (0.90, True), (0.88, False), (0.80, True), (0.70, False), (0.60, True), (0.40, False)]


def test_confusion_counts() -> None:
    p = tune.confusion(SCORED, 0.80)
    assert (p.tp, p.fp, p.fn, p.tn) == (3, 1, 1, 2)
    assert p.precision == 0.75 and p.recall == 0.75


def test_choose_picks_the_lowest_threshold_meeting_precision() -> None:
    points = tune.sweep(SCORED, [0.5, 0.85, 0.89, 0.95])
    best = tune.choose(points, target=0.9)
    assert best is not None and best.threshold == 0.89  # 0.85 lets the 0.88 false positive in
    assert tune.choose(tune.sweep([(0.9, False)], [0.5]), target=0.9) is None


def test_bootstrap_interval_contains_the_point_estimate() -> None:
    low, high = tune.bootstrap_precision(SCORED * 10, 0.80, n=500)
    assert low <= 0.75 <= high


def test_report_leaves_out_unsure_and_counts_agreement() -> None:
    ps = [_pair(1), _pair(2), _pair(3),
          Pair(id="P004", source="synthetic", kind="same_customer_other_type", a="x", b="y", generator_label=False)]
    labels = {"P001": "dup", "P002": "dup", "P003": "unsure", "P004": "dup"}
    md, data = tune.report(ps, labels, {"P001": 0.95, "P002": 0.91, "P003": 0.99, "P004": 0.40})
    assert data["label_counts"]["unsure"] == 1
    assert data["agreement"] == [2, 3]
    assert data["chosen"]["threshold"] == 0.50 and data["precision"] == 1.0
    assert "Chosen threshold: 0.50" in md


def test_hybrid_scores_flag_fact_matches_at_any_threshold() -> None:
    hyb = tune.hybrid_scores({"P001": 0.30, "P002": 0.90}, {"P001": True})
    assert hyb == {"P001": tune.FACTS_SCORE, "P002": 0.90}
    assert tune.confusion([(hyb["P001"], True)], 0.99).tp == 1


def test_split_is_fixed_balanced_and_stratified() -> None:
    ps = [_pair(i) for i in range(1, 11)] + [
        Pair(id=f"P1{i:02d}", source="synthetic", kind="same_customer_other_type", a="x", b="y",
             generator_label=False) for i in range(10)]
    a, b = tune.split_halves(ps)
    assert len(a) == len(b) == 10 and not {p.id for p in a} & {p.id for p in b}
    assert Counter(p.kind for p in a) == Counter(p.kind for p in b)
    assert [p.id for p in a] == [p.id for p in tune.split_halves(list(reversed(ps)))[0]]   # order-independent


def test_report_includes_hybrid_and_held_out_sections() -> None:
    ps = [_pair(i) for i in range(1, 9)]
    labels = {p.id: "dup" for p in ps}
    md, data = tune.report(ps, labels, {p.id: 0.2 for p in ps}, {p.id: True for p in ps})
    assert data["hybrid"]["recall"] == 1.0 and data["hybrid"]["cosine_at_pipeline"]["tp"] == 0
    assert len(data["held_out"]["hybrid"]) == 2 and "Held-out" in md
