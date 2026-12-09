"""Public-demo guard rails: DEMO_MODE hides /docs, and DEMO_DAILY_CASE_CAP stops cases and
assistant questions with a 429 once the day's allowance is used up."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from app import demo
from app.demo import DailyCap, DailyCapReached, day_start

from tests.conftest import UPI_TEXT, file, login, make_client


class Day:
    """A settable 'today' for DailyCap."""

    def __init__(self, day: date) -> None:
        self.day = day

    def __call__(self) -> date:
        return self.day


# ---------- pure: settings and the counter ----------


def test_demo_mode_is_off_unless_set() -> None:
    assert not demo.demo_mode({})
    assert not demo.demo_mode({"DEMO_MODE": "0"})
    assert demo.demo_mode({"DEMO_MODE": "1"})
    assert demo.demo_mode({"DEMO_MODE": " True "})


def test_cap_defaults_to_50_in_demo_mode_and_off_otherwise() -> None:
    assert demo.daily_cap({}) == 0
    assert demo.daily_cap({"DEMO_MODE": "1"}) == 50
    assert demo.daily_cap({"DEMO_MODE": "1", "DEMO_DAILY_CASE_CAP": "7"}) == 7
    assert demo.daily_cap({"DEMO_DAILY_CASE_CAP": "7"}) == 7
    assert demo.daily_cap({"DEMO_MODE": "1", "DEMO_DAILY_CASE_CAP": "0"}) == 0


def test_demo_contact_is_never_a_real_address() -> None:
    assert demo.demo_contact(201) == "customer201@example.invalid"


def test_cap_refuses_after_n_and_asks_the_database_once_per_day() -> None:
    asked: list[datetime] = []
    cap = DailyCap(2, lambda start: asked.append(start) or 0, Day(date(2026, 12, 9)))
    cap.take()
    cap.take()
    with pytest.raises(DailyCapReached):
        cap.take()
    assert asked == [day_start(date(2026, 12, 9))]


def test_cap_starts_from_what_the_database_already_counted() -> None:
    """A restart must not hand out a fresh allowance."""
    cap = DailyCap(3, lambda start: 2, Day(date(2026, 12, 9)))
    cap.take()
    with pytest.raises(DailyCapReached):
        cap.take()


def test_cap_resets_on_a_new_day() -> None:
    today = Day(date(2026, 12, 9))
    cap = DailyCap(1, lambda start: 0, today)
    cap.take()
    with pytest.raises(DailyCapReached):
        cap.take()
    today.day = date(2026, 12, 10)
    cap.take()


def test_cap_of_zero_never_refuses_and_never_asks_the_database() -> None:
    def boom(start: datetime) -> int:
        raise AssertionError("must not be called")

    cap = DailyCap(0, boom)
    for _ in range(100):
        cap.take()


# ---------- API ----------


def test_docs_are_off_in_demo_mode(db, test_db) -> None:
    with make_client(test_db, demo_mode=True) as client:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert client.get(path).status_code == 404, path
        assert client.get("/health").status_code == 200


def test_docs_stay_on_outside_demo_mode(client) -> None:
    assert client.get("/docs").status_code == 200
    assert client.get("/openapi.json").status_code == 200


def test_complaints_get_429_once_the_cap_is_hit(db, test_db) -> None:
    with make_client(test_db, demo_mode=True, demo_daily_cap=2) as client:
        assert file(client, key="idem-key-0001").status_code == 202
        assert file(client, key="idem-key-0002", text=UPI_TEXT + " Second.").status_code == 202
        third = file(client, key="idem-key-0003", text=UPI_TEXT + " Third.")
        assert third.status_code == 429
        assert "limit" in third.json()["detail"]
        assert db.execute("SELECT count(*) AS n FROM riq.cases").fetchone()[0] == 2


def test_a_repeated_request_costs_nothing_when_the_cap_is_hit(db, test_db) -> None:
    with make_client(test_db, demo_mode=True, demo_daily_cap=1) as client:
        first = file(client, key="idem-key-0001")
        assert first.status_code == 202
        again = file(client, key="idem-key-0001")  # same Idempotency-Key and body: replayed, not counted
        assert again.status_code == 202
        assert again.json()["case_id"] == first.json()["case_id"]
        assert file(client, key="idem-key-0002", text=UPI_TEXT + " Other.").status_code == 429


def test_assistant_questions_use_the_same_allowance(db, test_db) -> None:
    with make_client(test_db, demo_mode=True, demo_daily_cap=2) as client:
        case_id = file(client).json()["case_id"]
        headers = login(client)
        ask = {"question": "summary"}
        assert client.post(f"/v1/cases/{case_id}/assistant", json=ask, headers=headers).status_code == 200
        # one case + one question = 2 used
        assert client.post(f"/v1/cases/{case_id}/assistant", json=ask, headers=headers).status_code == 429
        assert file(client, key="idem-key-0002", text=UPI_TEXT + " Other.").status_code == 429
        # a missing case is a 404 and does not spend anything
        assert client.post("/v1/cases/RIQ-99999/assistant", json=ask, headers=headers).status_code == 404


def test_the_count_survives_a_restart(db, test_db) -> None:
    """The first app counts one case and one question; a fresh app on the same database must see both."""
    with make_client(test_db, demo_mode=True, demo_daily_cap=3) as client:
        case_id = file(client).json()["case_id"]
        client.post(f"/v1/cases/{case_id}/assistant", json={"question": "summary"}, headers=login(client))
    with make_client(test_db, demo_mode=True, demo_daily_cap=3) as restarted:
        assert file(restarted, key="idem-key-0002", text=UPI_TEXT + " Other.").status_code == 202
        assert file(restarted, key="idem-key-0003", text=UPI_TEXT + " Third.").status_code == 429


def test_no_cap_outside_demo_mode(db, test_db) -> None:
    with make_client(test_db) as client:
        for i in range(4):
            assert file(client, key=f"idem-key-000{i}", text=UPI_TEXT + f" n{i}").status_code == 202


# ---------- a database from before the later columns ----------

OLD_COLUMNS = ("escalation_level", "maker", "maker_action", "proposed_reply", "pending_from")


def test_migrate_upgrades_a_database_missing_the_newer_case_columns(db, test_db, monkeypatch) -> None:
    """The demo's Queue page returned 500 ("column escalation_level does not exist") on a database
    created before Stage 4's maker-checker. app.migrate must add the columns, and demo_up.sh runs it."""
    from app.migrate import migrate

    from tests.conftest import TEST_ROLE, TEST_ROLE_PW

    monkeypatch.setenv("RIQ_APP_DB_USER", TEST_ROLE)
    monkeypatch.setenv("RIQ_APP_DB_PASSWORD", TEST_ROLE_PW)
    db.execute("ALTER TABLE riq.cases " + ", ".join(f"DROP COLUMN {c}" for c in OLD_COLUMNS))
    try:
        with make_client(test_db, demo_mode=True) as client:
            with pytest.raises(Exception, match="escalation_level"):  # the 500 the demo showed
                client.get("/v1/cases", headers=login(client))
        migrate(test_db)
    finally:
        migrate(test_db)  # never leave the shared test database without the columns
    with make_client(test_db, demo_mode=True) as client:
        headers = login(client)
        assert client.get("/v1/cases", headers=headers).status_code == 200
        assert client.get("/v1/dashboard", headers=headers).status_code == 200
