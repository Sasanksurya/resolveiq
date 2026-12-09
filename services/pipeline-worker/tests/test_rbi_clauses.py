"""config/rbi_clauses.yaml loads, and paraphrases are never marked verbatim."""

from riq_pipeline.rbi_clauses import load_clauses


def test_clauses_load_with_unique_ids_and_known_rules() -> None:
    clauses = load_clauses()
    assert 12 <= len(clauses) <= 40
    assert len({c.id for c in clauses}) == len(clauses)
    assert {c.rule for c in clauses} == {"TAT_2019", "LIABILITY_2017", "IOS_2021", "IOS_2026",
                                       "RBC_2025", "CARDS_2025"}
    assert all(c.url.startswith("https://www.rbi.org.in/") for c in clauses)


def test_the_rows_retrieval_depends_on_exist() -> None:
    ids = {c.id for c in load_clauses()}
    assert {"TAT2019-UPI-4A", "TAT2019-ATM-1A", "IOS2021-ESCALATION", "IOS2026-ESCALATION"} <= ids


def test_paraphrases_say_so() -> None:
    for c in load_clauses():
        assert c.text.startswith("Paraphrase:") == (not c.verbatim), c.id


def test_text_is_normalised_to_one_line() -> None:
    assert all("\n" not in c.text and "  " not in c.text for c in load_clauses())
