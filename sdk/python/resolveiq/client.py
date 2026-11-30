"""The client. One dependency (httpx); plain dataclasses, no generated code."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx

SIGNATURE_HEADER = "X-RIQ-Signature"
SIGNATURE_TOLERANCE_S = 300


class ApiError(Exception):
    """A non-2xx answer from the gateway."""

    def __init__(self, status_code: int, detail: Any) -> None:
        super().__init__(f"ResolveIQ API error {status_code}: {detail}")
        self.status_code, self.detail = status_code, detail


class WebhookSignatureError(Exception):
    """The webhook body was not signed with your secret, was changed, or is too old (a replay)."""


@dataclass(frozen=True)
class Accepted:
    case_id: str
    status: str
    duplicate_request: bool = False
    idempotency_key: str = ""


@dataclass(frozen=True)
class StatusMessage:
    status: str
    text: str
    at: str | None = None


@dataclass(frozen=True)
class CaseStatus:
    """Customer-safe: status and messages only, never complaint text or amounts."""
    case_id: str
    status: str                      # Registered | In progress | Resolved
    filed_at: str
    updated_at: str
    messages: list[StatusMessage] = field(default_factory=list)

    @classmethod
    def from_json(cls, d: dict) -> CaseStatus:
        return cls(d["case_id"], d["status"], d["filed_at"], d["updated_at"],
                   [StatusMessage(m["status"], m["text"], m.get("at")) for m in d.get("messages", [])])


class _Complaints:
    def __init__(self, client: ResolveIQ) -> None:
        self._c = client

    def create(self, customer_id: int, text: str, txn_ref: str | None = None,
               idempotency_key: str | None = None) -> Accepted:
        """File a complaint. Retrying with the same idempotency_key never creates a second case."""
        key = idempotency_key or f"sdk-{uuid.uuid4()}"
        body = self._c._request("POST", "/v1/complaints", json={"customer_id": customer_id, "text": text,
                                                                  "txn_ref": txn_ref},
                                headers={"Idempotency-Key": key})
        return Accepted(body["case_id"], body["status"], bool(body.get("duplicate_request")), key)

    def status(self, case_id: str) -> CaseStatus:
        return CaseStatus.from_json(self._c._request("GET", f"/v1/complaints/{case_id}/status"))

    def wait_until(self, case_id: str, statuses: set[str], timeout_s: float = 120, every_s: float = 2.0) -> CaseStatus:
        """Poll status() until it is one of `statuses` (e.g. {"Resolved"}); TimeoutError otherwise."""
        end = time.monotonic() + timeout_s
        while True:
            current = self.status(case_id)
            if current.status in statuses:
                return current
            if time.monotonic() >= end:
                raise TimeoutError(f"{case_id} is still {current.status!r}")
            time.sleep(every_s)


class _Customers:
    def __init__(self, client: ResolveIQ) -> None:
        self._c = client

    def complaints(self, customer_id: int) -> list[CaseStatus]:
        return [CaseStatus.from_json(d) for d in self._c._request("GET", f"/v1/customers/{customer_id}/complaints")]


class _Webhooks:
    @staticmethod
    def sign(body: bytes, secret: str, ts: int | None = None) -> str:
        """The header value ResolveIQ sends (useful in your own tests)."""
        ts = int(time.time()) if ts is None else ts
        mac = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
        return f"t={ts},v1={mac}"

    @staticmethod
    def verify(body: bytes, header: str | None, secret: str, now: float | None = None,
               tolerance_s: int = SIGNATURE_TOLERANCE_S) -> dict:
        """Check X-RIQ-Signature over the RAW body, then return the parsed event.
        Raises WebhookSignatureError on a missing, wrong or expired signature."""
        try:
            parts = dict(p.split("=", 1) for p in (header or "").split(","))
            ts = int(parts["t"])
        except (ValueError, KeyError) as exc:
            raise WebhookSignatureError("missing or malformed signature header") from exc
        if abs((time.time() if now is None else now) - ts) > tolerance_s:
            raise WebhookSignatureError("signature timestamp outside the allowed window (replay?)")
        expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, parts.get("v1", "")):
            raise WebhookSignatureError("signature does not match")
        return json.loads(body)


class ResolveIQ:
    """Client for the bank-facing ResolveIQ API (authenticated with the bank's API key)."""

    def __init__(self, base_url: str, api_key: str, timeout_s: float = 20.0,
                 transport: httpx.BaseTransport | None = None, headers: dict[str, str] | None = None) -> None:
        self._http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout_s, transport=transport,
                                  headers={"X-API-Key": api_key, "User-Agent": "resolveiq-python/0.1.0",
                                           **(headers or {})})
        self.complaints = _Complaints(self)
        self.customers = _Customers(self)
        self.webhooks = _Webhooks()

    def _request(self, method: str, path: str, **kwargs) -> Any:
        r = self._http.request(method, path, **kwargs)
        if r.is_error:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise ApiError(r.status_code, detail)
        return r.json()

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> ResolveIQ:
        return self

    def __exit__(self, *_) -> None:
        self.close()
