"""Keeps Fyers API usage inside the plan limits.

Fyers (from 16 Oct 2026) limits Data APIs (quotes, history...) to
5/second, 50/minute and 5,000/day on the Standard plan. Exceeding the
per-minute limit more than 3 times in a day blocks the user for the rest of the
day, so every call is throttled *before* it is sent, with a safety margin.

Set FYERS_PLAN=prime (environment variable) for the higher Prime limits.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))


@dataclass(frozen=True)
class Limits:
    per_second: int
    per_minute: int
    per_day: int


# Official limits minus a safety margin.
PLANS = {
    "standard": {"data": Limits(4, 40, 4500), "user": Limits(8, 150, 90000)},
    "prime": {"data": Limits(8, 400, 450000), "user": Limits(8, 400, 450000)},
}
COOLDOWN_AFTER_429 = 65  # seconds


class RateLimiter:
    """Thread-safe sliding-window limiter with a persisted daily counter."""

    def __init__(self, name: str, limits: Limits, usage_file: Path | None = None,
                 clock=time.monotonic, wall=time.time):
        self.name = name
        self.limits = limits
        self.usage_file = usage_file
        self._clock = clock
        self._wall = wall
        self._lock = threading.Lock()
        self._second: deque[float] = deque()
        self._minute: deque[float] = deque()
        self._blocked_until = 0.0
        self._day = ""
        self._day_count = 0
        self._load_usage()

    # ---- daily counter (survives restarts) ---------------------------
    def _today(self) -> str:
        return datetime.fromtimestamp(self._wall(), IST).date().isoformat()

    def _load_usage(self) -> None:
        self._day = self._today()
        if not self.usage_file:
            return
        try:
            data = json.loads(self.usage_file.read_text(encoding="utf-8"))
            if data.get("date") == self._day:
                self._day_count = int(data.get(self.name, 0))
        except (OSError, ValueError, TypeError):
            pass

    def _save_usage(self) -> None:
        if not self.usage_file:
            return
        try:
            try:
                data = json.loads(self.usage_file.read_text(encoding="utf-8"))
                if data.get("date") != self._day:
                    data = {}
            except (OSError, ValueError):
                data = {}
            data.update({"date": self._day, self.name: self._day_count})
            tmp = self.usage_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, self.usage_file)
        except OSError:
            log.warning("Could not save API usage counter", exc_info=True)

    # ---- public API --------------------------------------------------
    def wait_time(self) -> float:
        """Seconds until a call would be allowed (inf if the daily budget is used up)."""
        with self._lock:
            return self._wait_locked(self._clock())

    def _wait_locked(self, now: float) -> float:
        if self._today() != self._day:
            self._day, self._day_count = self._today(), 0
        if self._day_count >= self.limits.per_day:
            return float("inf")
        while self._second and now - self._second[0] >= 1.0:
            self._second.popleft()
        while self._minute and now - self._minute[0] >= 60.0:
            self._minute.popleft()
        waits = [0.0, self._blocked_until - now]
        if len(self._second) >= self.limits.per_second:
            waits.append(1.0 - (now - self._second[0]))
        if len(self._minute) >= self.limits.per_minute:
            waits.append(60.0 - (now - self._minute[0]))
        return max(waits)

    def acquire(self, timeout: float = 120.0) -> bool:
        """Block until a call is allowed. False if not possible within ``timeout``."""
        deadline = self._clock() + timeout
        while True:
            with self._lock:
                now = self._clock()
                wait = self._wait_locked(now)
                if wait <= 0:
                    self._second.append(now)
                    self._minute.append(now)
                    self._day_count += 1
                    self._save_usage()
                    return True
            if wait == float("inf") or now + wait > deadline:
                return False
            time.sleep(min(wait + 0.01, 1.0))

    def report_rate_limited(self) -> None:
        """Fyers said -429: stop all calls for a while."""
        with self._lock:
            self._blocked_until = self._clock() + COOLDOWN_AFTER_429
        log.warning("Fyers %s API rate limit hit (-429); pausing %ss", self.name, COOLDOWN_AFTER_429)

    def usage(self) -> dict:
        with self._lock:
            self._wait_locked(self._clock())
            return {"used_today": self._day_count, "daily_limit": self.limits.per_day,
                    "per_minute": self.limits.per_minute,
                    "last_minute": len(self._minute),
                    "paused": self._blocked_until > self._clock()}

    def fraction_used(self) -> float:
        return self._day_count / self.limits.per_day if self.limits.per_day else 1.0


def make_limiters(data_dir: Path, plan: str | None = None) -> dict[str, RateLimiter]:
    plan = (plan or os.environ.get("FYERS_PLAN") or "standard").strip().lower()
    if plan not in PLANS:
        log.warning("Unknown FYERS_PLAN '%s' - using standard limits", plan)
        plan = "standard"
    usage = data_dir / "api_usage.json"
    return {name: RateLimiter(name, lim, usage) for name, lim in PLANS[plan].items()}
