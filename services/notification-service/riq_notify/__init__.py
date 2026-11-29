"""ResolveIQ notifications.

    from riq_notify import Notification, Notifier
    Notifier.from_env().send(Notification(case_id="RIQ-10001", channel="email",
                                          to="you@example.com", subject="...", body="..."))

Senders are pluggable (senders.py). The default is ConsoleSender, which only
logs, so nothing is delivered until you set NOTIFY_MODE and the credentials.
"""

from riq_notify.models import Channel, Delivery, Notification
from riq_notify.notifier import Notifier, NotifyConfigError

__all__ = ["Channel", "Delivery", "Notification", "Notifier", "NotifyConfigError"]
