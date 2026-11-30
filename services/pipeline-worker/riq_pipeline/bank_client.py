"""Read-only HTTP client for the mock bank (services/mock-bank).

Only GET requests. Every failure becomes one of three typed errors so the
pipeline can route the case to a human instead of crashing.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from types import TracebackType

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from riq_pipeline.config import load_env
from riq_pipeline.schemas import Customer, Transaction, TransactionPage

DEFAULT_TIMEOUT_S = 5.0
PAGE_SIZE = 500  # the mock bank's maximum


class BankError(Exception):
    """Base class for every mock-bank failure."""


class BankNotFound(BankError):
    """The customer, account or transaction does not exist (HTTP 404)."""


class BankUnavailable(BankError):
    """Timeout, connection error or a 5xx from the bank."""


class BankBadResponse(BankError):
    """The bank answered, but not with what we expected (other 4xx, bad JSON or shape)."""


class CustomerContact(BaseModel):
    """Only the contact field of /customers/{id}; the pipeline's Customer model leaves it out on purpose."""

    model_config = ConfigDict(extra="ignore")
    email: str | None = None


class BankClient:
    def __init__(self, base_url: str, timeout_s: float = DEFAULT_TIMEOUT_S,
                 transport: httpx.BaseTransport | None = None) -> None:
        self._http = httpx.Client(base_url=base_url, timeout=timeout_s, transport=transport)

    @classmethod
    def from_env(cls) -> BankClient:
        load_env()
        url = os.environ.get("MOCK_BANK_URL", "").strip()
        if not url:
            raise RuntimeError("MOCK_BANK_URL is not set (see .env.example)")
        timeout = float(os.environ.get("MOCK_BANK_TIMEOUT_S") or DEFAULT_TIMEOUT_S)
        return cls(url, timeout)

    def __enter__(self) -> BankClient:
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                 tb: TracebackType | None) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    # ---------- endpoints ----------

    def get_customer(self, customer_id: int) -> Customer:
        return self._get(f"/customers/{customer_id}", Customer)

    def get_transaction(self, txn_ref: str) -> Transaction:
        return self._get(f"/transactions/{txn_ref}", Transaction)

    def get_contact(self, customer_id: int) -> str | None:
        """The customer's email, used only to deliver an approved reply (never stored by ResolveIQ)."""
        return self._get(f"/customers/{customer_id}", CustomerContact).email

    def iter_transactions(self, account_id: int) -> Iterator[Transaction]:
        """Every transaction on an account, newest first, fetched page by page."""
        offset = 0
        while True:
            page = self._get(f"/accounts/{account_id}/transactions", TransactionPage,
                             params={"limit": PAGE_SIZE, "offset": offset})
            yield from page.items
            offset += len(page.items)
            if not page.items or offset >= page.total:
                return

    # ---------- plumbing ----------

    def _get[M: BaseModel](self, path: str, model: type[M], params: dict | None = None) -> M:
        try:
            response = self._http.get(path, params=params)
        except httpx.TimeoutException as exc:
            raise BankUnavailable(f"mock bank timed out on GET {path}") from exc
        except httpx.TransportError as exc:
            raise BankUnavailable(f"mock bank unreachable on GET {path}: {exc}") from exc
        if response.status_code == 404:
            raise BankNotFound(f"not found: GET {path}")
        if response.status_code >= 500:
            raise BankUnavailable(f"mock bank error {response.status_code} on GET {path}")
        if response.status_code != 200:
            raise BankBadResponse(f"unexpected {response.status_code} on GET {path}")
        try:
            return model.model_validate_json(response.content)
        except ValidationError as exc:
            raise BankBadResponse(f"unexpected response shape on GET {path}") from exc
