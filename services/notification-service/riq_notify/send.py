"""Send one message by hand, to check your credentials.

    uv run python -m riq_notify.send --channel telegram --to <chat id> --body "Hello from ResolveIQ"
    uv run python -m riq_notify.send --channel email --to you@example.com --subject Test --body "Hello"

Uses NOTIFY_MODE from .env: with the default (console) it only logs. Set
NOTIFY_MODE=test and put yourself on ALLOWED_EMAILS / TELEGRAM_ALLOWED_CHAT_IDS
to really send.
"""

from __future__ import annotations

import argparse
import logging
import sys

from riq_notify.models import Notification
from riq_notify.notifier import Notifier


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--channel", choices=["email", "telegram"], required=True)
    parser.add_argument("--to", required=True)
    parser.add_argument("--subject", default="ResolveIQ test message")
    parser.add_argument("--body", required=True)
    parser.add_argument("--case-id", default="RIQ-TEST")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    delivery = Notifier.from_env().send(Notification(case_id=args.case_id, channel=args.channel, to=args.to,
                                                     subject=args.subject, body=args.body))
    print(f"{delivery.status}: {delivery.channel} to {delivery.to} via {delivery.sender}"
          f"{' - ' + delivery.detail if delivery.detail else ''}")
    return 0 if delivery.status in ("sent", "logged") else 1


if __name__ == "__main__":
    sys.exit(main())
