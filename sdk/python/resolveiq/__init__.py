"""ResolveIQ Python SDK.

    from resolveiq import ResolveIQ

    client = ResolveIQ("https://riq.example.bank", api_key="...")
    accepted = client.complaints.create(customer_id=201, text="My UPI payment ...", txn_ref="UPI684866618892")
    status = client.complaints.status(accepted.case_id)

    # In your webhook endpoint:
    event = client.webhooks.verify(raw_body, request.headers["X-RIQ-Signature"], secret)
"""

from resolveiq.client import (
    Accepted,
    ApiError,
    CaseStatus,
    ResolveIQ,
    StatusMessage,
    WebhookSignatureError,
)

__all__ = ["Accepted", "ApiError", "CaseStatus", "ResolveIQ", "StatusMessage", "WebhookSignatureError"]
__version__ = "0.1.0"
