"""Intraday -> Index intraday trade: NIFTY 50 and BANK NIFTY crossing Day H5 / Day L5 on 5-minute candles.

Levels - the same Pine Script daily zones as the stock lists (see scanner.py):
    H5 = day open + ADR(5)/2      L5 = day open - ADR(5)/2      (H10 / L10 use ADR(10))
ADR(n) = average (high - low) of the last n *completed* daily candles. The day open is the open
of the day's first 5-minute candle (09:15), which for an index is the day's opening value.

Capture: every 5-minute candle of the day where
    above H5: the candle closed above H5 and the candle before did not   (ta.crossover(close, H5))
    below L5: the candle closed below L5 and the candle before did not   (ta.crossunder(close, L5))
The day's first candle counts if it closes beyond the level. Each capture keeps the candle time, the
closing price (the capture price), the level and whether it also closed beyond H10 / L10.

Runs 8 seconds after every 5-minute candle closes (09:20:08 ... 15:30:08), two Fyers calls each
time. Each run re-checks the whole day from the candles, so crossings that happened while the app
was off are still captured when it starts ("found later"). Captures are never removed.

The final candle (15:25-15:30) is judged only by the live run at 15:30: after the close, Fyers'
data for it carries NSE's official closing value instead of the last trade (as in scanner.py).

Saved per session in data/index_trades/YYYY-MM-DD.json.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

from .config import CredentialsError
from .fyers_service import IST, FyersAuthError
from .scanner import CANDLE, CLOSE_T, OPEN_T, SCAN_DELAY, _at, _beyond, _num, clean_candles, compute_levels

log = logging.getLogger(__name__)

INDICES = (
    {"key": "nifty", "label": "NIFTY 50", "symbol": "NSE:NIFTY50-INDEX", "tv": "NSE:NIFTY"},
    {"key": "banknifty", "label": "BANK NIFTY", "symbol": "NSE:NIFTYBANK-INDEX", "tv": "NSE:BANKNIFTY"},
)
SIDES = ("H5", "L5")
LIVE_GRACE = 120          # a capture made within this many seconds of its candle's close is "live"
HISTORY_DAYS = 30         # past sessions shown on the page
ALERT_MAX_AGE = 15 * 60   # seconds after its candle closed that a capture is still worth an alert
VERSION = 1


def crossings(candles: list, level: float, side: str, last_end: int) -> list[list]:
    """Every completed candle (ending at or before ``last_end``) that crossed the level."""
    done = clean_candles(candles, last_end)
    out, prev = [], False
    for c in done:
        beyond = _beyond(_num(c[4]), level, side)
        if beyond and not prev:
            out.append(c)
        prev = beyond
    return out


def _hm(ts: int) -> str:
    return datetime.fromtimestamp(ts, IST).strftime("%H:%M")


def alert_text(e: dict, label: str, session: date) -> str:
    """Telegram message for one capture (HTML)."""
    up = e["side"] == "H5"
    word, zone10 = ("above", "H10") if up else ("below", "L10")
    level, close = e["level"], e["close"]
    lines = [
        f"{'🟢' if up else '🔴'} <b>{label} crossed {word} Day {e['side']}</b>",
        f"Candle {_hm(e['t'])}–{_hm(e['t'] + CANDLE)} · {session.strftime('%a %d %b')}",
        f"Close <b>{close:,.2f}</b> · {e['side']} {level:,.2f} ({close - level:+,.2f})",
    ]
    if e.get("past10"):
        lines.append(f"Also closed {word} {zone10}")
    if not e.get("live"):
        found = datetime.fromisoformat(e["found_at"]).strftime("%H:%M") if e.get("found_at") else "later"
        lines.append(f"<i>Found late at {found} - the app wasn't running when this candle closed</i>")
    return "\n".join(lines)


class IndexTrader:
    def __init__(self, svc, data_dir: Path, *, now=None, notifier=None):
        self.svc = svc
        self.notifier = notifier                 # notify.Telegram, or None for no alerts
        self._queued: set[tuple] = set()        # alerts handed to the notifier, not yet answered
        self.dir = data_dir / "index_trades"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.daily_file = data_dir / "index_daily.json"
        self._now = now or (lambda: datetime.now(IST))
        self._lock = threading.RLock()
        self._run_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.daily: dict = self._read(self.daily_file, {})
        self.day: dict | None = None             # current session's saved state
        self.status = "Starting…"
        self.next_run: datetime | None = None
        self._load_latest()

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
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(tmp, path)

    def _file(self, session: date) -> Path:
        return self.dir / f"{session.isoformat()}.json"

    def _sessions(self) -> list[dict]:
        out = []
        for f in sorted(self.dir.glob("*.json"), reverse=True)[:HISTORY_DAYS + 1]:
            data = self._read(f, None)
            if isinstance(data, dict) and data.get("version") == VERSION:
                out.append(data)
        return out

    def _load_latest(self) -> None:
        sessions = self._sessions()
        self.day = sessions[0] if sessions else None

    # ------------------------------------------------------------ fyers
    def _daily_ranges(self, idx: dict, session: date) -> list[float]:
        """Completed daily ranges before ``session``, newest first (cached; 1 call per index per day)."""
        entry = self.daily.get(idx["key"]) or {}
        if entry.get("for") != session.isoformat():
            start = (session - timedelta(days=30)).isoformat()
            end = (session - timedelta(days=1)).isoformat()
            resp = self.svc.history(idx["symbol"], "D", start, end, wait=60)
            if resp.get("s") not in ("ok", "no_data"):
                raise RuntimeError(f"{idx['label']} daily candles: {resp.get('message', resp)}")
            candles = [[datetime.fromtimestamp(int(c[0]), IST).date().isoformat(), *c[1:5]]
                       for c in resp.get("candles") or [] if isinstance(c, (list, tuple)) and len(c) >= 5]
            entry = {"for": session.isoformat(), "candles": candles}
            self.daily[idx["key"]] = entry
            self._write(self.daily_file, self.daily)
        prior = [c for c in entry.get("candles") or [] if c[0] < session.isoformat()]
        return [_num(h) - _num(lo) for _, _, h, lo, _ in reversed(prior[-10:])
                if _num(h) is not None and _num(lo) is not None]

    # ------------------------------------------------------------ the run
    def run_once(self) -> None:
        if not self._run_lock.acquire(blocking=False):
            return
        try:
            self._run()
        except (CredentialsError, FyersAuthError) as exc:
            self._set(f"Waiting for Fyers login: {str(exc).splitlines()[0]}")
        except Exception as exc:
            log.exception("Index intraday trade run failed")
            self._set(f"Run failed: {exc}. Retrying at the next 5-minute mark.")
        finally:
            self._run_lock.release()

    def _set(self, status: str) -> None:
        with self._lock:
            self.status = status

    def _run(self) -> None:
        now = self._now()
        today = now.date()
        if today.weekday() >= 5 or now < _at(today, OPEN_T) + timedelta(seconds=CANDLE):
            self._set("Market closed (weekend)" if today.weekday() >= 5 else
                      "Waiting for the first 5-minute candle (closes 09:20)")
            return
        close_dt = _at(today, CLOSE_T)
        finished = now >= close_dt + timedelta(seconds=LIVE_GRACE)
        if finished:
            last_end = int(close_dt.timestamp())
        else:
            mins = (now.hour * 60 + now.minute) - (OPEN_T[0] * 60 + OPEN_T[1])
            last_end = int(min(_at(today, OPEN_T) + timedelta(minutes=mins - mins % 5), close_dt).timestamp())

        candles_by: dict[str, list] = {}
        for idx in INDICES:
            resp = self.svc.history(idx["symbol"], "5", today.isoformat(), today.isoformat(), wait=60)
            if resp.get("s") not in ("ok", "no_data"):
                raise RuntimeError(f"{idx['label']} 5-minute candles: {resp.get('message', resp)}")
            candles_by[idx["key"]] = resp.get("candles") or []
        if not any(clean_candles(c, last_end) for c in candles_by.values()):
            self._set("No trading today (holiday)" if now >= _at(today, OPEN_T, 15 * 60) else
                      "Waiting for today's first candle")
            return

        prev = self.day if self.day and self.day.get("session") == today.isoformat() else None
        if prev is None:
            prev = self._read(self._file(today), None)
            if not isinstance(prev, dict) or prev.get("version") != VERSION:
                prev = None
        events: list[dict] = list(prev.get("events") or []) if prev else []
        seen = {(e["key"], e["side"], e["t"]) for e in events}
        final_start = int(close_dt.timestamp()) - CANDLE
        levels, latest, notes = {}, {}, []

        for idx in INDICES:
            done = clean_candles(candles_by[idx["key"]], last_end)
            if not done:
                continue
            lv = compute_levels(_num(done[0][1]), self._daily_ranges(idx, today))
            if not lv:
                notes.append(f"{idx['label']}: fewer than 5 completed days of history - no levels.")
                continue
            levels[idx["key"]] = lv
            latest[idx["key"]] = {"t": int(done[-1][0]), "close": _num(done[-1][4]),
                                  "high": max(_num(c[2]) for c in done), "low": min(_num(c[3]) for c in done)}
            for side in SIDES:
                level = lv["h5" if side == "H5" else "l5"]
                ext = lv["h10" if side == "H5" else "l10"]
                for c in crossings(candles_by[idx["key"]], level, side, last_end):
                    t = int(c[0])
                    if (idx["key"], side, t) in seen:
                        continue
                    if t == final_start and finished:
                        continue      # final candle after the close carries the official close - can't verify
                    close = _num(c[4])
                    age = now.timestamp() - (t + CANDLE)
                    if not (self.notifier and self.notifier.enabled):
                        alert = "off"
                    else:
                        alert = "pending" if age <= ALERT_MAX_AGE else "too_old"
                    events.append({
                        "key": idx["key"], "side": side, "t": t, "close": close, "level": level,
                        "past10": ext is not None and _beyond(close, ext, side),
                        "found_at": now.isoformat(timespec="seconds"),
                        "live": age <= LIVE_GRACE + SCAN_DELAY,
                        "alert": alert,
                    })
                    seen.add((idx["key"], side, t))
                    log.info("Index trade: %s crossed %s %s at %s close %.2f (level %.2f)", idx["label"],
                             "above" if side == "H5" else "below", side, _hm(t), close, level)

        if finished and not any(e["t"] == final_start for e in events) and not (prev or {}).get("final_live"):
            notes.append("The final candle (15:25–15:30) can only be judged live at 15:30 - after the close "
                         "Fyers' data for it carries NSE's official closing value.")
        events.sort(key=lambda e: (e["t"], e["key"], e["side"]))
        final_live = bool((prev or {}).get("final_live")) or (not finished and last_end == int(close_dt.timestamp()))
        day = {"version": VERSION, "session": today.isoformat(), "levels": levels, "latest": latest,
               "events": events, "latest_end": last_end, "notes": notes, "final_live": final_live,
               "saved_at": now.isoformat(timespec="seconds")}
        with self._lock:
            self._write(self._file(today), day)
            self.day = day
            self.status = "Market closed - final for this session" if finished else "Live"
        self._send_alerts(day)

    # ------------------------------------------------------------ alerts
    def _send_alerts(self, day: dict) -> None:
        """Hand every pending capture of this session to the notifier (once)."""
        if not self.notifier:
            return
        session = date.fromisoformat(day["session"])
        labels = {i["key"]: i["label"] for i in INDICES}
        for e in day["events"]:
            eid = (day["session"], e["key"], e["side"], e["t"])
            if e.get("alert") != "pending" or eid in self._queued:
                continue
            ok = self.notifier.notify(alert_text(e, labels.get(e["key"], e["key"]), session),
                                      on_sent=lambda eid=eid: self._mark(eid, "sent"),
                                      on_dropped=lambda eid=eid: self._mark(eid, "failed"),
                                      created=e["t"] + CANDLE)
            if ok:
                self._queued.add(eid)

    def _mark(self, eid: tuple, state: str) -> None:
        """Called from the notifier's thread when an alert was delivered or given up."""
        session, key, side, t = eid
        with self._lock:
            self._queued.discard(eid)
            day = self.day if self.day and self.day.get("session") == session else \
                self._read(self._file(date.fromisoformat(session)), None)
            if not isinstance(day, dict):
                return
            for e in day.get("events") or []:
                if (e["key"], e["side"], e["t"]) == (key, side, t):
                    e["alert"] = state
                    e["alert_at"] = self._now().isoformat(timespec="seconds")
            self._write(self._file(date.fromisoformat(session)), day)

    # ------------------------------------------------------------ page data
    def snapshot(self) -> dict:
        with self._lock:
            day = json.loads(json.dumps(self.day)) if self.day else None
            status = self.status
            next_run = self.next_run
        sessions = [day] if day else []
        sessions += [s for s in self._sessions() if not day or s.get("session") != day.get("session")]
        return {
            "status": status,
            "next_run": next_run.strftime("%I:%M:%S %p") if next_run else None,
            "latest_end": day.get("latest_end") if day else None,
            "today": _session_view(day) if day else None,
            "history": [_session_view(s) for s in sessions[1:HISTORY_DAYS + 1]],
        }

    # ------------------------------------------------------------ scheduler
    def _next_time(self, now: datetime) -> datetime:
        d = now.date()
        open_dt, close_dt = _at(d, OPEN_T), _at(d, CLOSE_T)
        if now.weekday() < 5 and now < close_dt + timedelta(seconds=SCAN_DELAY):
            first = open_dt + timedelta(seconds=CANDLE + SCAN_DELAY)
            if now < first:
                return first
            k = int((now - open_dt).total_seconds() // CANDLE) + 1
            return min(open_dt + timedelta(seconds=k * CANDLE + SCAN_DELAY), close_dt + timedelta(seconds=SCAN_DELAY))
        nd = d + timedelta(days=1)
        while nd.weekday() >= 5:
            nd += timedelta(days=1)
        return _at(nd, OPEN_T) + timedelta(seconds=CANDLE + SCAN_DELAY)

    def _loop(self) -> None:
        log.info("Index intraday trade started")
        while not self._stop.is_set():
            self.run_once()
            nxt = self._next_time(self._now())
            with self._lock:
                self.next_run = nxt
            while not self._stop.is_set() and self._now() < nxt:
                self._stop.wait(min(5.0, max(0.5, (nxt - self._now()).total_seconds())))

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="index-trade", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


def _session_view(day: dict) -> dict:
    """Page rows for one session: per-index levels and every capture, with the move since."""
    levels, latest = day.get("levels") or {}, day.get("latest") or {}
    labels = {i["key"]: i for i in INDICES}
    indices = []
    for idx in INDICES:
        lv, last = levels.get(idx["key"]), latest.get(idx["key"]) or {}
        close = _num(last.get("close"))
        state = None
        if lv and close is not None:
            state = "Above H5" if close > lv["h5"] else "Below L5" if close < lv["l5"] else "Between L5 and H5"
        indices.append({"key": idx["key"], "label": idx["label"], "tv": idx["tv"], "levels": lv,
                        "close": close, "high": _num(last.get("high")), "low": _num(last.get("low")),
                        "as_of": _hm(int(last["t"]) + CANDLE) if last.get("t") else None, "state": state})
    rows = []
    for e in day.get("events") or []:
        idx = labels.get(e.get("key"))
        if not idx:
            continue
        cur = _num((latest.get(e["key"]) or {}).get("close"))
        close, level = _num(e.get("close")), _num(e.get("level"))
        move = None
        if cur is not None and close is not None:
            move = (cur - close) if e["side"] == "H5" else (close - cur)   # + = moved in the signal's direction
        found = datetime.fromisoformat(e["found_at"]).strftime("%H:%M") if e.get("found_at") else ""
        rows.append({"index": idx["label"], "key": idx["key"], "tv": idx["tv"], "side": e["side"],
                     "word": "above" if e["side"] == "H5" else "below",
                     "candle": f"{_hm(e['t'])}–{_hm(e['t'] + CANDLE)}", "close": close,
                     "level": level, "dist": close - level if close is not None and level is not None else None,
                     "past10": bool(e.get("past10")), "live": bool(e.get("live")), "found": found,
                     "move": move, "alert": e.get("alert") or "off"})
    session = day.get("session")
    return {"session": date.fromisoformat(session).strftime("%a %d %b %Y") if session else "-",
            "indices": indices, "rows": rows, "notes": list(day.get("notes") or []),
            "candle": (f"{_hm(day['latest_end'] - CANDLE)}–{_hm(day['latest_end'])}"
                       if day.get("latest_end") else None)}
