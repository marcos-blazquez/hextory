"""Clock and Sleeper ports — inject fakes in unit tests."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime:
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class Sleeper(Protocol):
    """Injected wait so tests never sleep (DES-0011)."""

    def sleep(self, seconds: float) -> None:
        ...


class SystemSleeper:
    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)
