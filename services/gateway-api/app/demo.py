"""Guard rails for the public laptop demo (DEMO_MODE=1, see README "Live demo").

* demo_mode(): /docs, /redoc and /openapi.json are switched off, and the worker looks up a
  made-up address for every customer instead of asking the bank (so no real contact is used).
* DailyCap: at most DEMO_DAILY_CASE_CAP new cases plus case-assistant questions per IST day.
  Both spend the free Groq quota, so both count. Over the cap the API answers 429.

The count lives in this process (one uvicorn worker, as in compose) and is seeded from the
database on the first call of each day, so a restart does not hand out a fresh allowance.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from datetime import date, datetime, time

from riq_pipeline.money import IST

DEFAULT_DEMO_CAP = 50
_ON = {"1", "true", "yes"}


def demo_mode(env: dict[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return (env.get("DEMO_MODE") or "0").strip().lower() in _ON


def daily_cap(env: dict[str, str] | None = None) -> int:
    """DEMO_DAILY_CASE_CAP; in demo mode an unset cap defaults to 50. 0 = no cap."""
    env = os.environ if env is None else env
    raw = (env.get("DEMO_DAILY_CASE_CAP") or "").strip()
    if raw:
        return max(0, int(raw))
    return DEFAULT_DEMO_CAP if demo_mode(env) else 0


def demo_contact(customer_id: int) -> str:
    """A made-up address (.invalid never resolves), used in place of the bank's contact in demo mode."""
    return f"customer{customer_id}@example.invalid"


def ist_today() -> date:
    return datetime.now(IST).date()


def day_start(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=IST)


class DailyCapReached(Exception):
    """Today's demo allowance is used up."""


class DailyCap:
    """Counts cases and assistant questions for the current IST day. cap <= 0 never refuses."""

    def __init__(self, cap: int, used_since: Callable[[datetime], int],
                 today: Callable[[], date] = ist_today) -> None:
        self.cap, self._used_since, self._today = cap, used_since, today
        self._lock = threading.Lock()
        self._day: date | None = None
        self._used = 0

    def take(self) -> None:
        """Use one slot or raise DailyCapReached. A slot is spent when the work is attempted,
        even if it later fails: the Groq call it protects has already been made."""
        if self.cap <= 0:
            return
        with self._lock:
            day = self._today()
            if day != self._day:
                self._day, self._used = day, self._used_since(day_start(day))
            if self._used >= self.cap:
                raise DailyCapReached(f"demo limit of {self.cap} a day reached")
            self._used += 1
