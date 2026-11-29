"""BankClient against a mocked HTTP layer (respx): parsing, paging and typed errors."""

from decimal import Decimal

import httpx
import pytest
import respx

from riq_pipeline.bank_client import (BankBadResponse, BankClient, BankNotFound,
                                      BankUnavailable)

BASE = "http://bank.test"


def _txn(n: int) -> dict:
    return {"id": n, "txn_ref": f"UPI{n}", "account_id": 7, "loan_id": None, "channel": "UPI",
            "direction": "debit", "amount": "12000.10", "status": "pending",
            "counterparty": "x@okaxis", "description": "UPI paid to x@okaxis",
            "created_at": "2026-11-20T14:05:00+05:30"}


@pytest.fixture
def client():
    with BankClient(BASE, timeout_s=1) as c:
        yield c


@respx.mock
def test_get_transaction_parses_money_as_decimal(client: BankClient) -> None:
    respx.get(f"{BASE}/transactions/UPI1").respond(json=_txn(1))
    t = client.get_transaction("UPI1")
    assert t.amount == Decimal("12000.10") and isinstance(t.amount, Decimal)
    assert t.created_at.utcoffset().total_seconds() == 5.5 * 3600


@respx.mock
def test_iter_transactions_follows_pages(client: BankClient) -> None:
    route = respx.get(f"{BASE}/accounts/7/transactions")
    route.side_effect = [
        httpx.Response(200, json={"account_id": 7, "total": 3, "limit": 2, "offset": 0,
                                  "items": [_txn(1), _txn(2)]}),
        httpx.Response(200, json={"account_id": 7, "total": 3, "limit": 2, "offset": 2,
                                  "items": [_txn(3)]}),
    ]
    assert [t.id for t in client.iter_transactions(7)] == [1, 2, 3]
    assert route.calls[1].request.url.params["offset"] == "2"


@respx.mock
@pytest.mark.parametrize(("response", "error"), [
    (httpx.Response(404, json={"detail": "not found"}), BankNotFound),
    (httpx.Response(503), BankUnavailable),
    (httpx.Response(422, json={}), BankBadResponse),
    (httpx.Response(200, text="not json"), BankBadResponse),
    (httpx.Response(200, json={"id": "wrong shape"}), BankBadResponse),
])
def test_http_failures_become_typed_errors(client: BankClient, response, error) -> None:
    respx.get(f"{BASE}/customers/1").mock(return_value=response)
    with pytest.raises(error):
        client.get_customer(1)


@respx.mock
@pytest.mark.parametrize("exc", [httpx.ReadTimeout("slow"), httpx.ConnectError("refused")])
def test_timeouts_and_connection_errors_are_unavailable(client: BankClient, exc) -> None:
    respx.get(f"{BASE}/customers/1").mock(side_effect=exc)
    with pytest.raises(BankUnavailable):
        client.get_customer(1)


def test_from_env_requires_mock_bank_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("riq_pipeline.bank_client.load_env", lambda: None)
    monkeypatch.delenv("MOCK_BANK_URL", raising=False)
    with pytest.raises(RuntimeError, match="MOCK_BANK_URL"):
        BankClient.from_env()
