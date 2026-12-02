"""Swing: Nifty 500 stocks closing near Month-H5 / Month-L5 (daily chart).

Monthly zones - translated from the Pine Script "Volume Candle with FII/DII data":

    mopen  = open of the current month (its first trading day's open)
    AMR(n) = average of (high - low) of the last n *completed* monthly candles
    Month-H5 = mopen + AMR(5) / 2        Month-L5 = mopen - AMR(5) / 2
    Month-H10 / Month-L10 use AMR(10)

As with the daily zones, request.security() without lookahead uses completed
months on every historical bar (only TradingView's live bar - and the last
trading day of a month - briefly includes the current month's own range).

A stock is listed when its daily close is within 0.5% of Month-H5 or Month-L5,
on either side: |close - level| / level < 0.5%.

Runs automatically after the market closes (16:00 IST, once NSE's official
closing prices are out). Fyers budget:
  * monthly levels: one daily-history call per stock, once a month (cached)
  * each evening: closes for all 500 stocks from quotes - 10 calls
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

from . import universe
from .config import CredentialsError
from .fyers_service import IST, FyersAuthError

log = logging.getLogger(__name__)

INDEX_SYMBOL = "NSE:NIFTY50-INDEX"
NEAR = 0.005                      # 0.5%
RUN_AT = (16, 0)                  # IST, after official closing prices are published
MARKET_OPEN = (9, 15)
MONTHS_BACK = 11                  # completed months fetched (AMR10 needs 10)


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def month_key(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def months_before(d: date, n: int) -> date:
    """First day of the month ``n`` months before ``d``'s month."""
    y, m = d.year, d.month - n
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, 1)


def monthly_levels(daily: list, session: date) -> dict | None:
    """Pine monthly zones from daily candles [[date_iso, o, h, l, c], ...] (any order)."""
    months: dict[str, dict] = {}
    for c in sorted((c for c in daily if isinstance(c, (list, tuple)) and len(c) >= 5), key=lambda c: c[0]):
        d = str(c[0])
        if d > session.isoformat():
            continue
        o, h, lo = _num(c[1]), _num(c[2]), _num(c[3])
        if o is None or h is None or lo is None:
            continue
        k = d[:7]
        m = months.setdefault(k, {"open": o, "high": h, "low": lo})
        m["high"] = max(m["high"], h)
        m["low"] = min(m["low"], lo)
    cur = months.get(month_key(session))
    if not cur:
        return None
    completed = [months[k] for k in sorted(months) if k < month_key(session)]
    ranges = [m["high"] - m["low"] for m in reversed(completed)]       # newest first: mr1, mr2, ...
    if len(ranges) < 5:
        return None                                                    # Pine: mr5 = na -> no line
    amr5 = sum(ranges[:5]) / 5
    amr10 = sum(ranges[:10]) / 10 if len(ranges) >= 10 else None
    mopen = cur["open"]
    return {"open": mopen, "amr5": amr5, "amr10": amr10,
            "h5": mopen + amr5 / 2, "l5": mopen - amr5 / 2,
            "h10": mopen + amr10 / 2 if amr10 is not None else None,
            "l10": mopen - amr10 / 2 if amr10 is not None else None}


def near_levels(close: float | None, lv: dict | None, near: float = NEAR) -> list[dict]:
    """Zones the close is within ``near`` of (signed distance in %)."""
    out = []
    if close is None or not lv:
        return out
    for zone, key in (("Month-H5", "h5"), ("Month-L5", "l5")):
        level = lv.get(key)
        if not level:
            continue
        dist = (close - level) / level
        if abs(dist) < near:
            out.append({"zone": zone, "level": level, "dist_pct": dist * 100})
    return out


class SwingScanner:
    def __init__(self, svc, data_dir: Path, *, now=None, download_universe: bool = True):
        self.svc = svc
        self.data_dir = data_dir
        self.out_dir = data_dir / "swing"
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.cache_file = data_dir / "monthly_levels.json"
        self._now = now or (lambda: datetime.now(IST))
        self._download_universe = download_universe
        self._lock = threading.RLock()
        self._run_lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

        self.stocks: list[universe.Stock] = []
        self.universe_source = ""
        self.cache: dict = self._read(self.cache_file, {})
        self.result: dict | None = None
        self.status = "Waiting for the first run (after market close)"
        self.progress: tuple[int, int] | None = None
        self.running = False
        self.next_run: datetime | None = None
        self._load_latest_result()

    # ------------------------------------------------------------ files
    @staticmethod
    def _read(path: Path, default):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    @staticmethod
    def _write(path: Path, data) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)

    def _load_latest_result(self) -> None:
        files = sorted(self.out_dir.glob("*.json"))
        for f in reversed(files):
            data = self._read(f, None)
            if isinstance(data, dict) and data.get("version") == 1:
                self.result = data
                self.status = "Done"
                return

    def _set(self, status=None, progress=None) -> None:
        with self._lock:
            if status is not None:
                self.status = status
            self.progress = progress

    # ------------------------------------------------------------ helpers
    def market_hours(self, now: datetime) -> bool:
        mins = now.hour * 60 + now.minute
        return now.weekday() < 5 and MARKET_OPEN[0] * 60 + MARKET_OPEN[1] <= mins < RUN_AT[0] * 60 + RUN_AT[1]

    def _last_session(self, now: datetime) -> date:
        today = now.date()
        resp = self.svc.history(INDEX_SYMBOL, "D", (today - timedelta(days=20)).isoformat(), today.isoformat())
        if resp.get("s") != "ok":
            raise RuntimeError(f"Couldn't load trading calendar: {resp.get('message', resp)}")
        days = sorted({datetime.fromtimestamp(int(c[0]), IST).date() for c in resp.get("candles") or []
                       if isinstance(c, (list, tuple)) and c})
        if not days:
            raise RuntimeError("Trading calendar is empty")
        # During market hours today's session isn't closed yet: use the previous one.
        if days[-1] == today and self.market_hours(now):
            days = days[:-1]
        return days[-1]

    # ------------------------------------------------------------ the run
    def run_once(self) -> None:
        if not self._run_lock.acquire(blocking=False):
            return
        with self._lock:
            self.running = True
        try:
            self._run()
        except (CredentialsError, FyersAuthError) as exc:
            log.warning("Swing scan waiting for Fyers login: %s", str(exc).splitlines()[0])
            self._set(f"Waiting for Fyers login: {str(exc).splitlines()[0]}")
        except Exception as exc:
            log.exception("Swing scan failed")
            self._set(f"Run failed: {exc}")
        finally:
            with self._lock:
                self.running = False
                self.progress = None
            self._run_lock.release()

    def _run(self) -> None:
        now = self._now()
        if not self.stocks:
            self._set("Loading the Nifty 500 list")
            self.stocks, self.universe_source = universe.load(self.data_dir, self._download_universe, "nifty500")
        session = self._last_session(now)
        mk = month_key(session)

        # 1) Monthly levels - once per month per stock
        # Levels are fixed for the whole month; earlier failures are retried.
        todo = [s for s in self.stocks
                if self.cache.get(s.fyers, {}).get("month") != mk or "error" in self.cache[s.fyers]]
        start = months_before(session, MONTHS_BACK).isoformat()
        for i, stock in enumerate(todo, 1):
            if self._stop.is_set():
                return
            self._set(f"Loading monthly levels ({i}/{len(todo)}) - once a month, ~1.5 s per stock "
                      "within Fyers' limits", (i, len(todo)))
            resp = self.svc.history(stock.fyers, "D", start, session.isoformat(), wait=90)
            if resp.get("code") == -429:
                log.warning("Monthly levels paused by rate limit: %s", resp.get("message"))
                break
            candles = [[datetime.fromtimestamp(int(c[0]), IST).date().isoformat(), *c[1:5]]
                       for c in resp.get("candles") or [] if isinstance(c, (list, tuple)) and len(c) >= 5]
            entry = {"month": mk, "fetched_through": session.isoformat(), "levels": None}
            if resp.get("s") in ("ok", "no_data"):
                entry["levels"] = monthly_levels(candles, session)
            else:
                entry["error"] = str(resp.get("message", "failed"))
            self.cache[stock.fyers] = entry
            if i % 25 == 0:
                self._write(self.cache_file, self.cache)
        self._write(self.cache_file, self.cache)

        # 2) Closing prices for every stock - 10 quote calls
        self._set("Fetching closing prices")
        resp = self.svc.quotes([s.fyers for s in self.stocks], wait=90)
        if resp.get("s") != "ok" and not resp.get("d"):
            raise RuntimeError(f"quotes failed: {resp.get('message', resp)}")
        quotes = {}
        for item in resp.get("d") or []:
            v = item.get("v") if isinstance(item, dict) and isinstance(item.get("v"), dict) else {}
            if item.get("n") and item.get("s", "ok") == "ok":
                quotes[item["n"]] = {"close": _num(v.get("lp")), "chp": _num(v.get("chp"))}

        # 3) Near Month-H5 / Month-L5
        rows, no_levels, no_quote = [], 0, 0
        for stock in self.stocks:
            entry = self.cache.get(stock.fyers, {})
            lv = entry.get("levels") if entry.get("month") == mk else None
            if not lv:
                no_levels += 1
                continue
            q = quotes.get(stock.fyers)
            if not q or q["close"] is None:
                no_quote += 1
                continue
            for hit in near_levels(q["close"], lv):
                rows.append({
                    "symbol": stock.symbol, "name": stock.name,
                    "sector": universe.short_sector(stock.industry), "industry": stock.industry,
                    "close": q["close"], "chg_pct": q["chp"], "month_open": lv["open"],
                    "zone": hit["zone"], "level": hit["level"], "dist_pct": hit["dist_pct"],
                    "side": "above" if hit["dist_pct"] >= 0 else "below",
                })
        rows.sort(key=lambda r: abs(r["dist_pct"]))
        notes = []
        if no_levels:
            notes.append(f"{no_levels} stocks have no monthly levels (fewer than 5 completed months of "
                         "history, or their data couldn't be loaded)")
        if no_quote:
            notes.append(f"{no_quote} stocks had no closing price")
        result = {
            "version": 1, "session": session.isoformat(), "month": mk,
            "generated_at": self._now().isoformat(timespec="seconds"),
            "rows": rows, "notes": notes, "universe": f"{len(self.stocks)} stocks · {self.universe_source}",
            "after_close": not (session == now.date() and self.market_hours(now)),
        }
        self._write(self.out_dir / f"{session.isoformat()}.json", result)
        with self._lock:
            self.result = result
        self._set("Done")

    # ------------------------------------------------------------ page data
    def snapshot(self) -> dict:
        with self._lock:
            r = self.result or {}
            session = r.get("session")
            gen = r.get("generated_at")
            return {
                "session": datetime.fromisoformat(session).strftime("%d %b %Y") if session else None,
                "month": datetime.strptime(r["month"], "%Y-%m").strftime("%b %Y") if r.get("month") else None,
                "generated_at": datetime.fromisoformat(gen).strftime("%d %b %I:%M %p") if gen else None,
                "rows": list(r.get("rows") or []),
                "notes": list(r.get("notes") or []),
                "universe": r.get("universe", ""),
                "status": self.status,
                "running": self.running,
                "progress": list(self.progress) if self.progress else None,
                "next_run": self.next_run.strftime("%a %d %b %I:%M %p") if self.next_run else None,
                "market_hours": self.market_hours(self._now()),
            }

    # ------------------------------------------------------------ scheduler
    def _last_run_time(self, now: datetime) -> datetime:
        """Most recent weekday 16:00 at or before ``now``."""
        d = now.date()
        while True:
            t = datetime(d.year, d.month, d.day, RUN_AT[0], RUN_AT[1], tzinfo=IST)
            if d.weekday() < 5 and t <= now:
                return t
            d -= timedelta(days=1)

    def _due_now(self, now: datetime) -> bool:
        """At start-up: run if there are no results since the last scheduled run time."""
        gen = (self.result or {}).get("generated_at")
        if not gen:
            return True
        return datetime.fromisoformat(gen) < self._last_run_time(now)

    def _next_time(self, now: datetime) -> datetime:
        d = now.date()
        run = datetime(d.year, d.month, d.day, RUN_AT[0], RUN_AT[1], tzinfo=IST)
        if now.weekday() < 5 and now < run:
            return run
        nd = d + timedelta(days=1)
        while nd.weekday() >= 5:
            nd += timedelta(days=1)
        return datetime(nd.year, nd.month, nd.day, RUN_AT[0], RUN_AT[1], tzinfo=IST)

    def request_run(self) -> bool:
        """Manual "Run now" (only outside market hours)."""
        if self.market_hours(self._now()) or self.running:
            return False
        self._wake.set()
        return True

    def _loop(self) -> None:
        log.info("Swing scanner started")
        if self._due_now(self._now()):
            self.run_once()
        while not self._stop.is_set():
            nxt = self._next_time(self._now())
            with self._lock:
                self.next_run = nxt
            while not self._stop.is_set() and self._now() < nxt and not self._wake.is_set():
                self._wake.wait(min(30.0, max(0.5, (nxt - self._now()).total_seconds())))
            if self._stop.is_set():
                break
            self._wake.clear()
            self.run_once()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="swing-scanner", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
