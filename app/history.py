"""History: the highest PE / CE writer strikes of every expiry, and their prices at expiry.

Two products, same rules, different expiry cycles:
  * Nifty Weekly       - NIFTY 50, weekly: every Tuesday.
  * Bank Nifty Expiry  - NIFTY BANK, monthly: the last Tuesday of the month.
In both, a holiday moves the expiry to the trading day before. The exact expiry
date is taken from Fyers' option chain (nearest expiry), so exchange holiday
shifts are already applied.

The series
  * Day one: the first trading day after the previous expiry - normally the
    Wednesday after it. Worked out from the index's real trading days.

Capture rules
  * 10:30 IST on day one: from the option chain of the series' expiry, take the
    strike with the highest Put OI and the strike with the highest Call OI and
    record both option prices. The two contracts are then fixed until expiry.
  * 14:30 IST on expiry day: record the price of the same two contracts.

If the app wasn't running at those moments:
  * started later on day one (before 15:30): strikes come from the OI at that
    time (past OI can't be fetched), prices are the 10:30 prices from 1-minute
    candles. Marked "late".
  * 14:30 missed: the 14:30 price is taken from 1-minute candles ("backfilled").
  * day one missed: the expiry is recorded as missed - a strike is never guessed
    from a later day's OI. Whole series the app was off for are recorded as
    missed too, so the history has a row for every expiry.
  * The very first series (empty history) can't have been watched from its day
    one, so it is captured at the next 10:30 and marked "mid-series".

The price "at 10:30" / "at 14:30" is the last traded price at that minute: the
live price then, or the close of the 1-minute candle that ends then.

Fyers budget per product: ~2 calls at 10:30 each trading day (calendar check +
chain), ~1 more on day one, 1-3 on expiry day.
Results: data/history/<product>.json (one record per expiry).
"""

from __future__ import annotations

import calendar
import json
import logging
import os
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from . import viewmodels as vm
from .config import CredentialsError
from .fyers_service import IST, FyersAuthError

log = logging.getLogger(__name__)

NIFTY = "NSE:NIFTY50-INDEX"
BANKNIFTY = "NSE:NIFTYBANK-INDEX"
ENTRY = (10, 30)
EXIT = (14, 30)
CLOSE = (15, 30)
GRACE = timedelta(minutes=2)       # capture within this of the target time counts as on time
STRIKES = 50                       # strikes either side of ATM (same range as the Intraday page)
RETRY = timedelta(minutes=2)       # wait after a failed attempt
EXIT_GIVE_UP_DAYS = 5              # stop trying to backfill a missed exit after this many days
CALENDAR_DAYS = 300                # furthest back the trading calendar is loaded (Fyers "D" limit is 366)
VERSION = 2


class _Retry(Exception):
    """Something needed from Fyers isn't available right now; try again later."""


def at(d: date, hm: tuple[int, int]) -> datetime:
    return datetime(d.year, d.month, d.day, hm[0], hm[1], tzinfo=IST)


def monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def last_tuesday(year: int, month: int) -> date:
    last = date(year, month, calendar.monthrange(year, month)[1])
    return last - timedelta(days=(last.weekday() - 1) % 7)


# ---------------------------------------------------------------- expiry cycles
class Cycle:
    """When a product's series are due. An "anchor" is the Tuesday a series is due on;
    the actual expiry is that Tuesday, or the last trading day before it."""

    name = ""

    def anchor_of(self, expiry: date) -> date:
        raise NotImplementedError

    def shift(self, anchor: date, n: int) -> date:
        raise NotImplementedError

    def expiry(self, anchor: date, trading: set[date]) -> date | None:
        days = [d for d in trading if anchor - timedelta(days=7) < d <= anchor]
        return max(days) if days else None

    def previous_expiry(self, expiry: date, trading: set[date]) -> date | None:
        return self.expiry(self.shift(self.anchor_of(expiry), -1), trading)

    def day_one(self, expiry: date, trading: set[date]) -> date | None:
        """First trading day after the previous expiry (None if the calendar doesn't reach back that far)."""
        prev = self.previous_expiry(expiry, trading)
        if prev is None:
            return None
        days = [d for d in trading if prev < d <= expiry]
        return min(days) if days else None


class Weekly(Cycle):
    name = "weekly"

    def anchor_of(self, expiry: date) -> date:
        return monday(expiry) + timedelta(days=1)      # a Monday expiry is a holiday-shifted Tuesday

    def shift(self, anchor: date, n: int) -> date:
        return anchor + timedelta(days=7 * n)


class Monthly(Cycle):
    name = "monthly"

    def anchor_of(self, expiry: date) -> date:
        return last_tuesday(expiry.year, expiry.month)

    def shift(self, anchor: date, n: int) -> date:
        m = anchor.year * 12 + anchor.month - 1 + n
        return last_tuesday(m // 12, m % 12 + 1)


WEEKLY, MONTHLY = Weekly(), Monthly()


@dataclass(frozen=True)
class Product:
    key: str             # URL / file name
    tab: str             # sub-tab label
    title: str           # card title
    index: str           # Fyers index symbol (option chain + trading calendar)
    index_label: str
    cycle: Cycle


    @property
    def file_name(self) -> str:
        return self.key.replace("-", "_") + ".json"


NIFTY_WEEKLY = Product("nifty-weekly", "Nifty Weekly", "NIFTY 50 weekly expiry", NIFTY, "NIFTY 50", WEEKLY)
BANKNIFTY_MONTHLY = Product("banknifty-monthly", "Bank Nifty Expiry", "BANK NIFTY monthly expiry", BANKNIFTY,
                            "BANK NIFTY", MONTHLY)


# Weekly helpers (kept as plain functions for scripts and tests)
def tuesday_of(d: date) -> date:
    return WEEKLY.anchor_of(d)


def series_expiry(tuesday: date, trading: set[date]) -> date | None:
    return WEEKLY.expiry(tuesday, trading)


def previous_expiry(expiry: date, trading: set[date]) -> date | None:
    return WEEKLY.previous_expiry(expiry, trading)


def day_one_of(expiry: date, trading: set[date]) -> date | None:
    return WEEKLY.day_one(expiry, trading)


# ---------------------------------------------------------------- parsing
def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _candles(resp) -> list[list]:
    if not isinstance(resp, dict):
        return []
    out = []
    for c in resp.get("candles") or []:
        if isinstance(c, (list, tuple)) and len(c) >= 5 and _num(c[0]) is not None:
            out.append(list(c))
    return out


def candle_dates(resp) -> set[date]:
    return {datetime.fromtimestamp(int(_num(c[0])), IST).date() for c in _candles(resp)}


def price_at(resp, when: datetime) -> float | None:
    """Last traded price at ``when`` from 1-minute candles.

    That's the close of the last candle that started before ``when`` (the 14:29
    candle closes at 14:30). If the contract didn't trade in the minutes before,
    the open of the first candle within 5 minutes after is used.
    """
    target = when.timestamp()
    candles = sorted(_candles(resp), key=lambda c: _num(c[0]))
    before = [c for c in candles if _num(c[0]) < target and _num(c[4]) is not None]
    if before and target - _num(before[-1][0]) <= 30 * 60:
        return _num(before[-1][4])
    after = [c for c in candles if target <= _num(c[0]) < target + 300 and _num(c[1]) is not None]
    return _num(after[0][1]) if after else None


def parse_chain(resp) -> dict:
    """Nearest expiry, spot and the highest-OI PE / CE rows (with their option symbols)."""
    oi = vm.build_oi_writers(resp)
    if oi["error"]:
        raise _Retry(f"Option chain: {oi['error']}")
    data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
    exp = data.get("expiryData")
    raw = exp[0].get("date") if isinstance(exp, list) and exp and isinstance(exp[0], dict) else None
    try:
        expiry = datetime.strptime(str(raw), "%d-%m-%Y").date()
    except ValueError as exc:
        raise _Retry(f"Option chain has no expiry date ({raw!r})") from exc
    spot = None
    for row in data.get("optionsChain") or []:
        if isinstance(row, dict) and not row.get("option_type"):
            spot = _num(row.get("ltp"))
            break
    legs = {}
    for side in ("pe", "ce"):
        b = oi[side]
        if not b or not b.get("symbol") or b.get("ltp") is None:
            raise _Retry(f"Option chain has no usable {side.upper()} data")
        legs[side] = b
    return {"expiry": expiry, "spot": spot, "pcr": oi["pcr"], **legs}


def _d(d: date) -> str:
    return d.strftime("%a %d %b")


# ---------------------------------------------------------------- the tracker
class ExpiryHistory:
    product: Product = NIFTY_WEEKLY

    def __init__(self, svc, data_dir: Path, *, now=None, product: Product | None = None):
        self.product = product or type(self).product
        self.svc = svc
        self.dir = data_dir / "history"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.file = self.dir / self.product.file_name
        self._now = now or (lambda: datetime.now(IST))
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._decided: str | None = None         # trading day whose 10:30 check is done
        self._retry_at: datetime | None = None
        self.status = "Waiting"
        self.records: dict[str, dict] = self._load()   # expiry ISO date -> record

    @property
    def cycle(self) -> Cycle:
        return self.product.cycle

    # ------------------------------------------------------------ files
    def _load(self) -> dict[str, dict]:
        try:
            data = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict) or data.get("version") != VERSION:
            return {}
        recs = data.get("records")
        return {k: v for k, v in recs.items() if isinstance(v, dict)} if isinstance(recs, dict) else {}

    def _save(self) -> None:
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": VERSION, "product": self.product.key, "records": self.records},
                                  indent=1), encoding="utf-8")
        os.replace(tmp, self.file)

    def _put(self, rec: dict) -> None:
        with self._lock:
            self.records[rec["expiry"]] = rec
            self._save()

    # ------------------------------------------------------------ fyers helpers
    def _history_price(self, symbol: str, day: date, hm: tuple[int, int]) -> float | None:
        resp = self.svc.history(symbol, "1", day.isoformat(), day.isoformat(), wait=30)
        if not isinstance(resp, dict) or resp.get("s") not in ("ok", "no_data"):
            return None
        return price_at(resp, at(day, hm))

    def _trading_days(self, start: date, end: date, resolution: str) -> set[date]:
        if start > end:
            return set()
        resp = self.svc.history(self.product.index, resolution, start.isoformat(), end.isoformat(), wait=30)
        if not isinstance(resp, dict) or resp.get("s") not in ("ok", "no_data"):
            msg = resp.get("message", resp) if isinstance(resp, dict) else resp
            raise _Retry(f"Couldn't load the trading calendar: {msg}")
        return candle_dates(resp)

    # ------------------------------------------------------------ the work
    def tick(self) -> None:
        """Do whatever is due now. Called every few seconds by the background thread."""
        now = self._now()
        if self._retry_at and now < self._retry_at:
            return
        try:
            self._enter(now)
            self._exit(now)
            self._retry_at = None
            self._set_status(now)
        except (CredentialsError, FyersAuthError) as exc:
            self._fail(now, f"Waiting for Fyers login: {str(exc).splitlines()[0]}")
        except _Retry as exc:
            self._fail(now, str(exc))
        except Exception as exc:
            log.exception("%s capture failed", self.product.tab)
            self._fail(now, f"{type(exc).__name__}: {exc}")

    def _fail(self, now: datetime, msg: str) -> None:
        self._retry_at = now + RETRY
        log.warning("%s: %s (retrying at %s)", self.product.tab, msg, self._retry_at.strftime("%H:%M"))
        with self._lock:
            self.status = f"{msg} - retrying at {self._retry_at.strftime('%I:%M %p')}"

    @staticmethod
    def _base(expiry: date, day_one: date | None, status: str, note: str | None = None) -> dict:
        return {"expiry": expiry.isoformat(), "day_one": day_one.isoformat() if day_one else None,
                "status": status, "entry": None, "exit": None, "pe": None, "ce": None,
                "notes": [note] if note else []}

    def _enter(self, now: datetime) -> None:
        today = now.date()
        if today.weekday() >= 5 or now < at(today, ENTRY) or self._decided == today.isoformat():
            return
        if today not in self._trading_days(today, today, "5"):
            self._decided = today.isoformat()
            log.info("%s: no trading on %s (holiday)", self.product.tab, today)
            return

        chain = parse_chain(self.svc.optionchain(self.product.index, strikecount=STRIKES, wait=30))
        expiry = chain["expiry"]
        with self._lock:
            fresh = not self.records
            if expiry.isoformat() in self.records:
                self._decided = today.isoformat()      # this series is already being tracked
                return
            latest = max((date.fromisoformat(k) for k in self.records), default=None)

        # Trading calendar from the last recorded expiry (or the previous series) up to today.
        prev_anchor = self.cycle.shift(self.cycle.anchor_of(expiry), -1)
        start = min(latest or expiry, prev_anchor - timedelta(days=10), today - timedelta(days=21))
        start = max(start, today - timedelta(days=CALENDAR_DAYS))
        trading = self._trading_days(start, today - timedelta(days=1), "D") | {today}
        day_one = self.cycle.day_one(expiry, trading)
        if day_one is None:
            raise _Retry("Couldn't work out the series' day one from the trading calendar")

        # Expiries the app was off for the whole series: keep a row for each.
        if latest:
            anchor = self.cycle.shift(self.cycle.anchor_of(latest), 1)
            while anchor < self.cycle.anchor_of(expiry):
                gap = self.cycle.expiry(anchor, trading)
                if gap and gap > latest and gap.isoformat() not in self.records:
                    self._put(self._base(gap, self.cycle.day_one(gap, trading), "missed",
                                         "The app wasn't running during this series."))
                anchor = self.cycle.shift(anchor, 1)

        if day_one < today and not fresh:
            self._decided = today.isoformat()
            self._put(self._base(expiry, day_one, "missed",
                                 f"The app wasn't running between 10:30 and 15:30 on day one ({_d(day_one)}), "
                                 "so the strikes weren't captured."))
            log.info("%s: expiry %s missed (day one was %s)", self.product.tab, expiry, day_one)
            return
        if now >= at(today, CLOSE):
            self._decided = today.isoformat()
            if not fresh:
                self._put(self._base(expiry, day_one, "missed",
                                     "The app started after the market closed on day one, so the 10:30 "
                                     "strikes couldn't be captured."))
            return                                        # fresh history: start at the next 10:30
        self._capture(now, expiry, day_one, chain, mid_series=day_one < today)
        self._decided = today.isoformat()

    def _capture(self, now: datetime, expiry: date, day_one: date, chain: dict, mid_series: bool) -> None:
        today = now.date()
        late = now > at(today, ENTRY) + GRACE
        prices = {s: chain[s]["ltp"] for s in ("pe", "ce")}
        source, notes = "live", []
        if mid_series:
            notes.append(f"History started on {_d(today)}; this series began on {_d(day_one)}, so its strikes "
                         f"are from {_d(today)} {now.strftime('%I:%M %p')}.")
        if late:
            hist = {s: self._history_price(chain[s]["symbol"], today, ENTRY) for s in ("pe", "ce")}
            if all(v is not None for v in hist.values()):
                prices, source = hist, "1-minute candles"
            else:
                notes.append(f"10:30 prices weren't available - prices are from {now.strftime('%I:%M %p')}.")
            if not mid_series:
                notes.insert(0, f"Captured late at {now.strftime('%I:%M %p')}: strikes are from the open "
                                "interest at that time.")

        rec = self._base(expiry, day_one, "open")
        rec.update({
            "entry": {"at": now.isoformat(timespec="seconds"), "late": late, "mid_series": mid_series,
                      "source": source, "spot": chain["spot"], "pcr": chain["pcr"]},
            "notes": notes,
        })
        for s in ("pe", "ce"):
            b = chain[s]
            rec[s] = {"symbol": b["symbol"], "strike": b["strike"], "oi": b["oi"], "oich": b["oich"],
                      "edge": bool(b.get("edge")), "entry": prices[s], "exit": None}
        self._put(rec)
        log.info("%s: expiry %s (day one %s) - PE %s @ %s, CE %s @ %s%s%s", self.product.tab, expiry, day_one,
                 rec["pe"]["strike"], rec["pe"]["entry"], rec["ce"]["strike"], rec["ce"]["entry"],
                 " (late)" if late else "", " (mid-series)" if mid_series else "")

    def _exit(self, now: datetime) -> None:
        index = self.product.index
        with self._lock:
            open_recs = [dict(r) for r in self.records.values() if r.get("status") == "open"]
        for rec in sorted(open_recs, key=lambda r: r["expiry"]):
            exp = date.fromisoformat(rec["expiry"])
            if now < at(exp, EXIT):
                continue
            on_time = now.date() == exp and now <= at(exp, EXIT) + GRACE
            pe_sym, ce_sym = rec["pe"]["symbol"], rec["ce"]["symbol"]
            prices: dict[str, float | None] = {pe_sym: None, ce_sym: None, index: None}
            source = "live"
            if on_time:
                resp = self.svc.quotes([pe_sym, ce_sym, index], wait=30)
                for item in (resp.get("d") or []) if isinstance(resp, dict) else []:
                    v = item.get("v") if isinstance(item, dict) and isinstance(item.get("v"), dict) else {}
                    if item.get("n") in prices and item.get("s", "ok") == "ok":
                        prices[item["n"]] = _num(v.get("lp"))
            if prices[pe_sym] is None or prices[ce_sym] is None:
                source = "1-minute candles"
                for sym in (pe_sym, ce_sym, index):
                    if prices[sym] is None:
                        prices[sym] = self._history_price(sym, exp, EXIT)
            if prices[pe_sym] is None or prices[ce_sym] is None:
                if (now.date() - exp).days >= EXIT_GIVE_UP_DAYS:
                    rec["status"] = "exit_missed"
                    rec["notes"] = [*rec.get("notes", []),
                                    "The 14:30 expiry-day prices couldn't be loaded from Fyers."]
                    self._put(rec)
                    continue
                raise _Retry("Expiry-day 14:30 prices aren't available from Fyers yet")
            rec["pe"] = {**rec["pe"], "exit": prices[pe_sym]}
            rec["ce"] = {**rec["ce"], "exit": prices[ce_sym]}
            rec["exit"] = {"at": now.isoformat(timespec="seconds"), "late": not on_time,
                           "source": source, "spot": prices[index]}
            rec["status"] = "closed"
            self._put(rec)
            log.info("%s: expiry %s closed - PE %s, CE %s%s", self.product.tab, rec["expiry"], prices[pe_sym],
                     prices[ce_sym], " (from candles)" if source != "live" else "")

    # ------------------------------------------------------------ status / schedule
    def next_event(self, now: datetime) -> tuple[str, datetime] | None:
        with self._lock:
            open_recs = [r for r in self.records.values() if r.get("status") == "open"]
        if open_recs:
            exp = date.fromisoformat(min(r["expiry"] for r in open_recs))
            if now < at(exp, EXIT) + timedelta(days=EXIT_GIVE_UP_DAYS):
                return "14:30 expiry-day capture", at(exp, EXIT)
        # Next day-one check: the day after the expiry being tracked, or the next 10:30.
        d = now.date()
        if open_recs:
            d = max(d, date.fromisoformat(min(r["expiry"] for r in open_recs)) + timedelta(days=1))
        for _ in range(14):
            if d.weekday() < 5 and (d > now.date() or (now < at(d, CLOSE) and self._decided != d.isoformat())):
                return "10:30 day-one check", max(at(d, ENTRY), now) if d == now.date() else at(d, ENTRY)
            d += timedelta(days=1)
        return None

    def _set_status(self, now: datetime) -> None:
        with self._lock:
            open_recs = [r for r in self.records.values() if r.get("status") == "open"]
        if open_recs:
            r = min(open_recs, key=lambda r: r["expiry"])
            text = f"Tracking expiry {_d(date.fromisoformat(r['expiry']))} - 14:30 capture on expiry day"
        else:
            nxt = self.next_event(now)
            text = f"Next: {nxt[0]} on {nxt[1].strftime('%a %d %b %I:%M %p')}" if nxt else "Idle"
        with self._lock:
            self.status = text

    def _sleep_for(self, now: datetime) -> float:
        """Wake exactly at 10:30 / 14:30, otherwise check every 30 s."""
        delays = [30.0]
        for hm in (ENTRY, EXIT):
            delta = (at(now.date(), hm) - now).total_seconds()
            if delta > 0:
                delays.append(delta)
        if self._retry_at:
            delays.append(max(0.0, (self._retry_at - now).total_seconds()))
        return max(0.5, min(delays))

    def _loop(self) -> None:
        log.info("%s history started", self.product.tab)
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(self._sleep_for(self._now()))

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name=f"history-{self.product.key}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------ page data
    def snapshot(self) -> dict:
        with self._lock:
            recs = [json.loads(json.dumps(r)) for r in self.records.values()]
            status = self.status
        rows = [_row(r) for r in sorted(recs, key=lambda r: r["expiry"], reverse=True)]
        nxt = self.next_event(self._now())
        return {"rows": rows, "status": status,
                "next": f"{nxt[0]} · {nxt[1].strftime('%a %d %b %I:%M %p')}" if nxt else None,
                "open": next((r for r in rows if r["status"] == "open"), None)}


class NiftyWeekly(ExpiryHistory):
    product = NIFTY_WEEKLY


class BankNiftyMonthly(ExpiryHistory):
    product = BANKNIFTY_MONTHLY


def _fmt_day(iso: str | None) -> str:
    return date.fromisoformat(iso).strftime("%a %d %b %Y") if iso else "-"


def _fmt_time(iso: str | None) -> str:
    return datetime.fromisoformat(iso).strftime("%a %d %b %I:%M %p") if iso else ""


def _leg(leg: dict | None) -> dict:
    if not leg:
        return {"symbol": "", "strike": None, "oi": None, "oich": None, "edge": False,
                "entry": None, "exit": None, "change": None, "change_pct": None}
    entry, exit_ = _num(leg.get("entry")), _num(leg.get("exit"))
    change = exit_ - entry if entry is not None and exit_ is not None else None
    return {"symbol": leg.get("symbol") or "", "strike": _num(leg.get("strike")), "oi": _num(leg.get("oi")),
            "oich": _num(leg.get("oich")), "edge": bool(leg.get("edge")), "entry": entry, "exit": exit_,
            "change": change, "change_pct": change / entry * 100 if change is not None and entry else None}


STATUS_LABELS = {"open": "Waiting for expiry", "closed": "Closed", "missed": "Missed",
                 "exit_missed": "Exit missing"}


def _row(r: dict) -> dict:
    pe, ce = _leg(r.get("pe")), _leg(r.get("ce"))
    entry_total = pe["entry"] + ce["entry"] if pe["entry"] is not None and ce["entry"] is not None else None
    exit_total = pe["exit"] + ce["exit"] if pe["exit"] is not None and ce["exit"] is not None else None
    change = exit_total - entry_total if entry_total is not None and exit_total is not None else None
    entry, exit_ = r.get("entry") or {}, r.get("exit") or {}
    exp = r.get("expiry")
    shifted = bool(exp) and date.fromisoformat(exp).weekday() != 1
    return {
        "status": r.get("status", ""),
        "status_label": STATUS_LABELS.get(r.get("status", ""), r.get("status", "")),
        "day_one": _fmt_day(r.get("day_one")), "expiry": _fmt_day(exp),
        "expiry_shifted": shifted,                     # not a Tuesday: holiday moved it earlier
        "pe": pe, "ce": ce,
        "entry_at": _fmt_time(entry.get("at")), "entry_late": bool(entry.get("late")),
        "mid_series": bool(entry.get("mid_series")),
        "entry_source": entry.get("source") or "", "entry_spot": _num(entry.get("spot")),
        "pcr": _num(entry.get("pcr")),
        "exit_at": _fmt_time(exit_.get("at")), "exit_late": bool(exit_.get("late")),
        "exit_source": exit_.get("source") or "", "exit_spot": _num(exit_.get("spot")),
        "total_entry": entry_total, "total_exit": exit_total, "total_change": change,
        "total_change_pct": change / entry_total * 100 if change is not None and entry_total else None,
        "notes": [str(n) for n in r.get("notes") or []],
    }
