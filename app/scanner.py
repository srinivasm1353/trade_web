"""Day H5 / Day L5 scanner for the Nifty 200 (5-minute candles).

Levels - translated from the Pine Script "Volume Candle with FII/DII data":

    dopen  = today's daily open
    ADR(n) = average of (high - low) of the last n *completed* daily candles
    H5 = dopen + ADR(5) / 2        L5 = dopen - ADR(5) / 2
    H10 = dopen + ADR(10) / 2      L10 = dopen - ADR(10) / 2

(On TradingView's live bar, request.security() without lookahead briefly uses
today's unfinished range as r1, which makes the lines move during the day. We
use the stable values - completed days only - which is what the chart shows
for every historical bar.)

Day H5 lists the stocks that CROSSED above H5 in the last 5 minutes: the latest
completed 5-minute candle closed above H5 and the candle before it closed at or
below H5 (Pine's ta.crossover(close, H5)). Day L5 is the mirror image
(ta.crossunder(close, L5)). Each scan replaces the lists. The day's first candle
counts as a crossing if it closes beyond the level, since the day opens between
L5 and H5 by definition.

The day's final candle (15:25-15:30) is judged only by the live scan at 15:30:08.
After the close NSE publishes the official closing price (a 30-minute weighted
average) and Fyers' data for the last candle then carries that price instead of
the last trade, so a check made later would be wrong. If the app wasn't running
at 15:30, the lists show the last candle that can be verified (15:20-15:25).

Fyers Data-API budget (Standard plan: 50 calls/min, 5,000/day) drives the design:
  * daily candles: 200 calls once per day, cached on disk
  * every 5 minutes: quotes for all 200 stocks in 4 calls (day high/low/LTP)
  * the scanner remembers which side of each level every stock last closed on;
    5-minute candles are fetched only where a crossing is possible and the
    quote can't settle it (price near the level, or side not yet known) -
    typically a handful of stocks per scan.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from . import universe
from .config import CredentialsError
from .fyers_service import IST, FyersAuthError

log = logging.getLogger(__name__)

INDEX_SYMBOL = "NSE:NIFTY50-INDEX"  # used to find NSE trading days
OPEN_T = (9, 15)
CLOSE_T = (15, 30)
CANDLE = 300                         # 5 minutes, in seconds
SCAN_DELAY = 8                       # seconds after a candle closes before scanning
NEAR_LEVEL = 0.002                   # re-check candles when LTP is within 0.2% of a level
MAX_QUOTE_LAG = 120                  # seconds; older snapshots can't stand in for a candle close
SIDES = ("H5", "L5")


def _at(d: date, hm: tuple[int, int], sec: int = 0) -> datetime:
    """``d`` at hh:mm IST, plus ``sec`` seconds."""
    return datetime(d.year, d.month, d.day, hm[0], hm[1], tzinfo=IST) + timedelta(seconds=sec)


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None  # drop NaN


def compute_levels(day_open: float | None, ranges: list[float]) -> dict | None:
    """Pine Script daily zones. ``ranges`` = completed daily ranges, newest first."""
    if day_open is None or day_open <= 0 or len(ranges) < 5:
        return None
    adr5 = sum(ranges[:5]) / 5
    adr10 = sum(ranges[:10]) / 10 if len(ranges) >= 10 else None
    return {
        "open": day_open, "adr5": adr5, "adr10": adr10,
        "h5": day_open + adr5 / 2, "l5": day_open - adr5 / 2,
        "h10": day_open + adr10 / 2 if adr10 is not None else None,
        "l10": day_open - adr10 / 2 if adr10 is not None else None,
    }


def _beyond(price: float, level: float, side: str) -> bool:
    return price > level if side == "H5" else price < level


def clean_candles(candles: list, last_end: int) -> list:
    """Completed candles up to ``last_end``, sorted by time, one per timestamp.

    Fyers sometimes returns a duplicate 09:15 candle at the end of the list
    when data is fetched after hours; the first occurrence of each time is kept.
    """
    by_time: dict[int, list] = {}
    for c in candles or []:
        if not isinstance(c, (list, tuple)) or len(c) < 5 or _num(c[4]) is None:
            continue
        try:
            t = int(c[0])
        except (TypeError, ValueError):
            continue
        if t + CANDLE <= last_end and t not in by_time:
            by_time[t] = list(c)
    return [by_time[t] for t in sorted(by_time)]


def latest_cross(candles: list, level: float, side: str, last_end: int) -> tuple[bool, bool | None, list | None]:
    """Did the candle ending at ``last_end`` cross the level?

    Returns (crossed, latest close is beyond the level, the latest candle).
    Crossing = latest close beyond AND previous close not beyond (strict, like
    ta.crossover / ta.crossunder). The day's first candle crosses if it closes beyond.
    """
    done = clean_candles(candles, last_end)
    if not done:
        return False, None, None
    last = done[-1]
    beyond = _beyond(_num(last[4]), level, side)
    if int(last[0]) + CANDLE != last_end:  # no trade in the latest window
        return False, beyond, None
    prev_beyond = _beyond(_num(done[-2][4]), level, side) if len(done) >= 2 else False
    return beyond and not prev_beyond, beyond, last


class Scanner:
    def __init__(self, svc, data_dir: Path, *, now=None, download_universe: bool = True):
        self.svc = svc
        self.data_dir = data_dir
        self.scan_dir = data_dir / "scans"
        self.scan_dir.mkdir(parents=True, exist_ok=True)
        self.daily_file = data_dir / "daily_candles.json"
        self._now = now or (lambda: datetime.now(IST))
        self._download_universe = download_universe

        self._lock = threading.RLock()        # guards the state below
        self._run_lock = threading.Lock()     # one scan at a time
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        self.stocks: list[universe.Stock] = []
        self._stock_index: dict[str, universe.Stock] = {}
        self.universe_source = ""
        self.trading_days: list[date] = []
        self._days_checked_at = 0.0
        self.daily: dict[str, dict] = self._read_json(self.daily_file, {})
        self.session: date | None = None
        self.levels: dict[str, dict] = {}
        self.quotes: dict[str, dict] = {}
        # side -> fyers -> {"end": candle end ts, "beyond": bool | None (unknown)}
        self.track: dict[str, dict[str, dict]] = {s: {} for s in SIDES}
        self.latest: dict[str, list[dict]] = {s: [] for s in SIDES}   # crossings in the latest candle
        self.latest_end = 0
        self.final_live = False   # final candle (15:25-15:30) was judged by the live 15:30 scan
        self.events: dict[str, list[dict]] = {s: [] for s in SIDES}   # every crossing today
        self.complete = False
        self.status = "Starting…"
        self.progress: tuple[int, int] | None = None
        self.last_scan: datetime | None = None
        self.next_scan: datetime | None = None
        self.notes: list[str] = []

    # ------------------------------------------------------------ helpers
    @staticmethod
    def _read_json(path: Path, default):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    @staticmethod
    def _write_json(path: Path, data) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)

    def _set(self, status: str | None = None, progress=None) -> None:
        with self._lock:
            if status is not None:
                self.status = status
            self.progress = progress

    # ------------------------------------------------------------ universe & calendar
    @property
    def _by_fyers(self) -> dict:
        if len(self._stock_index) != len(self.stocks):
            self._stock_index = {s.fyers: s for s in self.stocks}
        return self._stock_index

    def _ensure_universe(self) -> None:
        if not self.stocks:
            self.stocks, self.universe_source = universe.load(self.data_dir, self._download_universe)

    def _refresh_trading_days(self, now: datetime) -> None:
        """NSE sessions from the NIFTY 50 daily candles (1 call, refreshed when needed)."""
        today = now.date()
        stale = time.monotonic() - self._days_checked_at > 1800
        waiting_for_today = (now.weekday() < 5 and now >= _at(today, OPEN_T, 30)
                             and (not self.trading_days or self.trading_days[-1] < today)
                             and time.monotonic() - self._days_checked_at > 240)
        if self.trading_days and not stale and not waiting_for_today:
            return
        resp = self.svc.history(INDEX_SYMBOL, "D", (today - timedelta(days=40)).isoformat(), today.isoformat())
        if resp.get("s") != "ok":
            if not self.trading_days:
                raise RuntimeError(f"Couldn't load trading calendar: {resp.get('message', resp)}")
            return
        days = sorted({datetime.fromtimestamp(int(c[0]), IST).date() for c in resp.get("candles") or []
                       if isinstance(c, (list, tuple)) and c})
        if days:
            self.trading_days = days
            self._days_checked_at = time.monotonic()

    def _finished(self, session: date, now: datetime) -> bool:
        return now >= _at(session, CLOSE_T, 120)

    # ------------------------------------------------------------ daily candles
    def _ensure_daily(self, session: date, now: datetime) -> None:
        """Make sure every stock has final daily candles up to the needed day."""
        before = [d for d in self.trading_days if d < session]
        need_day = session if self._finished(session, now) else (before[-1] if before else None)
        if need_day is None:
            return
        cutoff = _at(need_day, CLOSE_T, 300).timestamp()  # candle is final 5 min after close
        todo = [s for s in self.stocks if self.daily.get(s.fyers, {}).get("fetched_at", 0) < cutoff]
        if not todo:
            return
        start = (need_day - timedelta(days=30)).isoformat()
        for i, stock in enumerate(todo, 1):
            if self._stop.is_set():
                return
            self._set(f"Loading daily ranges for the levels ({i}/{len(todo)}) - "
                      "first load of the day takes a few minutes within Fyers' limits", (i, len(todo)))
            resp = self.svc.history(stock.fyers, "D", start, now.date().isoformat(), wait=90)
            if resp.get("s") == "ok" or resp.get("s") == "no_data":
                candles = [[datetime.fromtimestamp(int(c[0]), IST).date().isoformat(), *c[1:5]]
                           for c in resp.get("candles") or [] if isinstance(c, (list, tuple)) and len(c) >= 5]
                self.daily[stock.fyers] = {"fetched_at": now.timestamp(), "candles": candles}
            elif resp.get("code") == -429:
                log.warning("Daily candles paused by rate limit: %s", resp.get("message"))
                break  # try again next cycle
            else:
                log.warning("Daily candles for %s failed: %s", stock.fyers, resp.get("message", resp))
                self.daily[stock.fyers] = {"fetched_at": now.timestamp(), "candles": [],
                                           "error": str(resp.get("message", "failed"))}
            if i % 20 == 0:
                self._write_json(self.daily_file, self.daily)
        self._write_json(self.daily_file, self.daily)
        self._set(progress=None)

    def _ranges_and_candle(self, fyers: str, session: date):
        candles = self.daily.get(fyers, {}).get("candles") or []
        s = session.isoformat()
        prior = [c for c in candles if c[0] < s]
        ranges = [h - lo for _, _, h, lo, _ in reversed(prior[-10:])
                  if _num(h) is not None and _num(lo) is not None]
        today = next((c for c in candles if c[0] == s), None)
        prev_close = _num(prior[-1][4]) if prior else None
        return ranges, today, prev_close

    # ------------------------------------------------------------ persistence
    def _scan_file(self, session: date) -> Path:
        return self.scan_dir / f"{session.isoformat()}.json"

    def _load_session(self, session: date) -> None:
        data = self._read_json(self._scan_file(session), {})
        if data.get("version") != 3:   # results from older logic versions
            data = {}
        self.track = {s: data.get("track", {}).get(s, {}) for s in SIDES}
        self.latest = {s: data.get("latest", {}).get(s, []) for s in SIDES}
        self.events = {s: data.get("events", {}).get(s, []) for s in SIDES}
        self.latest_end = int(data.get("latest_end") or 0)
        self.final_live = bool(data.get("final_live"))
        self.complete = bool(data.get("complete"))
        self.quotes = data.get("quotes", {})
        self.levels = {}

    def _save_session(self) -> None:
        if self.session:
            self._write_json(self._scan_file(self.session), {
                "version": 3, "session": self.session.isoformat(), "complete": self.complete,
                "track": self.track, "latest": self.latest, "latest_end": self.latest_end,
                "final_live": self.final_live,
                "events": self.events, "quotes": self.quotes,
                "saved_at": self._now().isoformat(timespec="seconds")})

    # ------------------------------------------------------------ the scan
    def run_once(self) -> None:
        if not self._run_lock.acquire(blocking=False):
            return
        try:
            self._scan()
        except (CredentialsError, FyersAuthError) as exc:
            log.warning("Scanner waiting for Fyers login: %s", str(exc).splitlines()[0])
            self._set(f"Waiting for Fyers login: {str(exc).splitlines()[0]}")
        except Exception as exc:  # keep the scheduler alive
            log.exception("Scan failed")
            self._set(f"Scan failed: {exc}. Retrying at the next 5-minute mark.")
        finally:
            self._run_lock.release()

    def _scan(self) -> None:
        now = self._now()
        self._ensure_universe()
        self._refresh_trading_days(now)
        if not self.trading_days:
            self._set("Waiting for trading calendar")
            return
        session = self.trading_days[-1]
        if session != self.session:
            with self._lock:
                self.session = session
                self._load_session(session)

        finished = self._finished(session, now)
        if finished and self.complete:
            self._set("Market closed - showing the final lists for this session")
            with self._lock:
                self.last_scan = self.last_scan or now
            return

        self._ensure_daily(session, now)

        # Latest completed 5-minute candle end for this session
        close_dt = _at(session, CLOSE_T)
        catch_up_note = None
        if finished:
            if self.final_live and self.latest_end == int(close_dt.timestamp()):
                last_end = close_dt           # judged live at 15:30 - keep it
            else:
                # Final candle's data now carries the official closing price: use the
                # last candle that can still be verified.
                last_end = close_dt - timedelta(seconds=CANDLE)
                catch_up_note = ("The app wasn't running at 15:30, so the final candle (15:25–15:30) "
                                 "can't be verified - after the close Fyers' data for it carries NSE's "
                                 "official closing price, not the last trade. Showing 15:20–15:25.")
        else:
            first_end = _at(session, OPEN_T) + timedelta(seconds=CANDLE)
            if now < first_end:
                self._set("Waiting for the first 5-minute candle (closes 09:20)")
                return
            minutes = (now.hour * 60 + now.minute) - (OPEN_T[0] * 60 + OPEN_T[1])
            last_end = min(_at(session, OPEN_T) + timedelta(minutes=minutes - minutes % 5), close_dt)
        last_end_ts = int(last_end.timestamp())

        # Day open / high / low / last price for every stock
        quotes: dict[str, dict] = {}
        quote_time = time.time()
        if not finished:
            self._set("Fetching quotes for 200 stocks")
            resp = self.svc.quotes([s.fyers for s in self.stocks], wait=90)
            if resp.get("s") != "ok" and not resp.get("d"):
                raise RuntimeError(f"quotes failed: {resp.get('message', resp)}")
            quote_time = time.time()
            for item in resp.get("d") or []:
                v = item.get("v") if isinstance(item, dict) and isinstance(item.get("v"), dict) else {}
                if item.get("n") and item.get("s", "ok") == "ok":
                    quotes[item["n"]] = {"open": _num(v.get("open_price")), "high": _num(v.get("high_price")),
                                         "low": _num(v.get("low_price")), "ltp": _num(v.get("lp")),
                                         "chp": _num(v.get("chp"))}
        levels: dict[str, dict] = {}
        for stock in self.stocks:
            ranges, day_candle, prev_close = self._ranges_and_candle(stock.fyers, session)
            q = quotes.get(stock.fyers)
            if q is None and day_candle is not None and finished:
                o, h, lo, c = (_num(x) for x in day_candle[1:5])
                chp = (c - prev_close) / prev_close * 100 if c is not None and prev_close else None
                q = {"open": o, "high": h, "low": lo, "ltp": c, "chp": chp}
            if q is None:
                q = self.quotes.get(stock.fyers)  # last known (e.g. a quote batch failed)
            if not q:
                continue
            quotes[stock.fyers] = q
            lv = compute_levels(q.get("open"), ranges)
            if lv:
                levels[stock.fyers] = lv

        # Decide, per stock and side, whether the latest candle crossed the level.
        # Settle it from the quote where that's certain; otherwise fetch candles.
        # After the close the "quote" is the official closing price, which is not the
        # close of any candle - only the day's high/low may be used to rule stocks out.
        quote_fresh = (not finished) and quote_time - last_end_ts <= MAX_QUOTE_LAG + SCAN_DELAY
        prev_end = last_end_ts - CANDLE
        new_state: dict[str, dict[str, dict]] = {s: {} for s in SIDES}
        crossed: dict[str, list[dict]] = {s: [] for s in SIDES}
        need: dict[str, tuple[int, set]] = {}  # fyers -> (priority, sides)

        for side in SIDES:
            key = "h5" if side == "H5" else "l5"
            for fyers, lv in levels.items():
                old = self.track[side].get(fyers)
                if old and old.get("end", 0) >= last_end_ts:
                    new_state[side][fyers] = old         # already decided for this candle
                    continue
                q = quotes[fyers]
                level = lv[key]
                extreme = q.get("high") if side == "H5" else q.get("low")
                ltp = q.get("ltp")
                if extreme is None or ltp is None:
                    continue
                if not _beyond(extreme, level, side):
                    # Never traded beyond the level today -> no close beyond it either.
                    new_state[side][fyers] = {"end": last_end_ts, "beyond": False}
                    continue
                band = level * NEAR_LEVEL
                far_inside = ltp < level - band if side == "H5" else ltp > level + band
                far_beyond = ltp > level + band if side == "H5" else ltp < level - band
                prev_beyond = old.get("beyond") if old and old.get("end") == prev_end else None
                if quote_fresh and far_inside:
                    new_state[side][fyers] = {"end": last_end_ts, "beyond": False}
                elif prev_beyond is True:
                    # Previous candle already closed beyond: no crossing is possible now.
                    # Record the side if the quote settles it, else leave it for the next scan.
                    settled = quote_fresh and far_beyond
                    new_state[side][fyers] = {"end": last_end_ts, "beyond": True if settled else None}
                else:
                    near = not far_inside and not far_beyond
                    pri, sides = need.get(fyers, (9, set()))
                    need[fyers] = (min(pri, 0 if prev_beyond is False else 1 if near else 2), sides | {side})

        # Fetch 5-minute candles where needed (one call covers both sides)
        order = sorted(need, key=lambda f: need[f][0])
        deadline = time.time() + (CANDLE - 45 if not finished else 3600)
        done = 0
        day = session.isoformat()
        for i, fyers in enumerate(order, 1):
            if self._stop.is_set() or time.time() > deadline:
                break
            self._set(f"Checking 5-minute candles ({i}/{len(order)})", (i, len(order)))
            resp = self.svc.history(fyers, "5", day, day, wait=70)
            if resp.get("s") not in ("ok", "no_data"):
                if resp.get("code") == -429:
                    break
                continue
            candles = resp.get("candles") or []
            for side in need[fyers][1]:
                level = levels[fyers]["h5" if side == "H5" else "l5"]
                hit, beyond, candle = latest_cross(candles, level, side, last_end_ts)
                new_state[side][fyers] = {"end": last_end_ts, "beyond": beyond}
                if hit:
                    crossed[side].append({"fyers": fyers, "t": int(candle[0]), "close": _num(candle[4]),
                                          "level": level})
            done += 1

        # Carry forward crossings already found for this candle (e.g. a re-run after a restart)
        if self.latest_end == last_end_ts:
            for side in SIDES:
                seen = {c["fyers"] for c in crossed[side]}
                crossed[side] += [c for c in self.latest[side] if c["fyers"] not in seen]

        pending = len(order) - done
        with self._lock:
            for side in SIDES:
                # stocks not decided this time keep "unknown" so the next scan checks them
                self.track[side] = {f: new_state[side].get(f, {"end": last_end_ts, "beyond": None})
                                    for f in levels}
                if self.latest_end != last_end_ts:
                    self.events[side] += [{"fyers": c["fyers"], "t": c["t"]} for c in crossed[side]]
                self.latest[side] = crossed[side]
            if self.latest_end != last_end_ts:
                self.final_live = (not finished) and last_end_ts == int(close_dt.timestamp())
            self.latest_end = last_end_ts
            self.quotes = quotes
            self.levels = levels
            self.last_scan = now
            self.complete = finished and pending == 0
            notes = []
            missing = len(self.stocks) - len(levels)
            if missing:
                notes.append(f"{missing} stocks have no levels yet (no open price or fewer than 5 days of history)")
            if pending:
                notes.append(f"{pending} stocks still to check - continuing at the next scan (Fyers rate limits)")
            if catch_up_note:
                notes.append(catch_up_note)
            self.notes = notes
        self._save_session()
        if finished:
            self._set("Market closed - final lists for this session")
        else:
            self._set("Live")

    # ------------------------------------------------------------ results for the page
    def snapshot(self) -> dict:
        with self._lock:
            out = {
                "session": self.session.strftime("%d %b %Y") if self.session else None,
                "live": bool(self.session and self.session == self._now().date()
                             and not self._finished(self.session, self._now())),
                "status": self.status,
                "progress": list(self.progress) if self.progress else None,
                "last_scan": self.last_scan.strftime("%I:%M:%S %p") if self.last_scan else None,
                "next_scan": self.next_scan.strftime("%I:%M %p") if self.next_scan else None,
                "universe": f"{len(self.stocks)} stocks · {self.universe_source}" if self.stocks else "",
                "levels_count": len(self.levels),
                "notes": list(self.notes),
            }
            window = ""
            if self.latest_end:
                end_dt = datetime.fromtimestamp(self.latest_end, IST)
                window = f"{(end_dt - timedelta(seconds=CANDLE)).strftime('%H:%M')}–{end_dt.strftime('%H:%M')}"
            out["window"] = window
            for side in SIDES:
                rows = []
                for c in self.latest[side]:
                    fyers = c["fyers"]
                    q = self.quotes.get(fyers, {})
                    lv = self.levels.get(fyers, {})
                    level = c.get("level") or lv.get("h5" if side == "H5" else "l5")
                    close = c.get("close")
                    stock = self._by_fyers.get(fyers)
                    ext = lv.get("h10" if side == "H5" else "l10")
                    earlier = sum(1 for e in self.events[side] if e["fyers"] == fyers and e["t"] < c["t"])
                    rows.append({
                        "symbol": fyers.split(":", 1)[-1].rsplit("-", 1)[0],
                        "fyers": fyers,
                        "name": stock.name if stock else "",
                        "sector": universe.short_sector(stock.industry) if stock else "",
                        "industry": stock.industry if stock else "",
                        "close": close, "level": level, "ltp": q.get("ltp"),
                        "dist_pct": (close - level) / level * 100 if close is not None and level else None,
                        "chg_pct": q.get("chp"),
                        "candle": datetime.fromtimestamp(c["t"], IST).strftime("%H:%M"),
                        "past10": close is not None and ext is not None and _beyond(close, ext, side),
                        "earlier_crossings": earlier,
                    })
                # Strongest move through the level first
                rows.sort(key=lambda r: -(abs(r["dist_pct"]) if r["dist_pct"] is not None else 0))
                out[side] = rows
        return out

    # ------------------------------------------------------------ scheduler
    def _next_run(self, now: datetime) -> datetime:
        d = now.date()
        open_dt, close_dt = _at(d, OPEN_T), _at(d, CLOSE_T)
        if now.weekday() < 5:
            holiday = (self.trading_days and self.trading_days[-1] < d
                       and now >= _at(d, OPEN_T, 0) + timedelta(minutes=15))
            if not holiday:
                if now < open_dt - timedelta(minutes=20):
                    return open_dt - timedelta(minutes=20)  # 08:55 - prepare daily ranges
                if now < close_dt + timedelta(seconds=SCAN_DELAY):
                    first = open_dt + timedelta(seconds=CANDLE + SCAN_DELAY)
                    if now < first:
                        return first
                    secs = (now - open_dt).total_seconds()
                    k = int(secs // CANDLE) + 1
                    nxt = open_dt + timedelta(seconds=k * CANDLE + SCAN_DELAY)
                    return min(nxt, close_dt + timedelta(seconds=SCAN_DELAY))
                after = close_dt + timedelta(minutes=6)  # final pass + tomorrow's ranges
                if now < after:
                    return after
        nd = d + timedelta(days=1)
        while nd.weekday() >= 5:
            nd += timedelta(days=1)
        return _at(nd, OPEN_T) - timedelta(minutes=20)

    def _loop(self) -> None:
        log.info("H5/L5 scanner started")
        while not self._stop.is_set():
            self.run_once()
            nxt = self._next_run(self._now())
            with self._lock:
                self.next_scan = nxt
            while not self._stop.is_set() and self._now() < nxt:
                self._stop.wait(min(5.0, max(0.5, (nxt - self._now()).total_seconds())))

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="h5l5-scanner", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
