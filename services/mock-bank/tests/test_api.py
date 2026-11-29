"""API tests against a seeded "bank_test" schema in the real Postgres."""

from decimal import Decimal

import psycopg
import pytest
from fastapi.testclient import TestClient

import seed


def test_health(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "db": "ok"}


def test_get_customer_returns_seeded_row(client: TestClient, seeded_data: seed.BankData) -> None:
    expected = seeded_data.customers[0]
    body = client.get(f"/customers/{expected.id}").json()
    assert body["full_name"] == expected.full_name
    assert body["pan"] == expected.pan
    assert [a["id"] for a in body["accounts"]] == [
        a.id for a in seeded_data.accounts if a.customer_id == expected.id
    ]


def test_customer_includes_loans(client: TestClient, seeded_data: seed.BankData) -> None:
    loan = seeded_data.loans[0]
    body = client.get(f"/customers/{loan.customer_id}").json()
    returned = {item["loan_number"]: item for item in body["loans"]}
    assert Decimal(returned[loan.loan_number]["emi_amount"]) == loan.emi_amount


def test_unknown_customer_is_404(client: TestClient) -> None:
    assert client.get("/customers/999999").status_code == 404


def test_account_transactions_newest_first(client: TestClient, seeded_data: seed.BankData) -> None:
    account_id = seeded_data.transactions[0].account_id
    expected_total = sum(1 for t in seeded_data.transactions if t.account_id == account_id)
    body = client.get(f"/accounts/{account_id}/transactions", params={"limit": 500}).json()
    assert body["total"] == expected_total == len(body["items"])
    times = [item["created_at"] for item in body["items"]]
    assert times == sorted(times, reverse=True)


def test_account_transactions_pagination(client: TestClient, seeded_data: seed.BankData) -> None:
    account_id = seeded_data.transactions[0].account_id
    url = f"/accounts/{account_id}/transactions"
    first = client.get(url, params={"limit": 2, "offset": 0}).json()["items"]
    second = client.get(url, params={"limit": 2, "offset": 2}).json()["items"]
    assert len(first) == len(second) == 2
    assert {t["id"] for t in first}.isdisjoint(t["id"] for t in second)


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 501}, {"offset": -1}])
def test_account_transactions_rejects_bad_paging(client: TestClient, params: dict) -> None:
    assert client.get("/accounts/1/transactions", params=params).status_code == 422


def test_unknown_account_is_404(client: TestClient) -> None:
    assert client.get("/accounts/999999/transactions").status_code == 404


def test_get_transaction_by_ref(client: TestClient, seeded_data: seed.BankData) -> None:
    for channel in ("UPI", "ATM", "CARD", "LOAN_EMI", "FEE"):
        txn = next(t for t in seeded_data.transactions if t.channel == channel)
        body = client.get(f"/transactions/{txn.txn_ref}").json()
        assert body["channel"] == channel
        assert Decimal(body["amount"]) == txn.amount
        assert body["status"] == txn.status


def test_unknown_transaction_is_404(client: TestClient) -> None:
    assert client.get("/transactions/UPI000000000000").status_code == 404


def test_only_get_routes_exposed(client: TestClient) -> None:
    methods = {m for route in client.app.routes for m in getattr(route, "methods", set())}
    assert methods <= {"GET", "HEAD"}
    assert client.post("/customers/1").status_code == 405


def test_db_sessions_are_read_only(client: TestClient) -> None:
    with client.app.state.pool.connection() as conn:
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            conn.execute("UPDATE accounts SET balance = 0 WHERE id = 1")
