"""Intraday -> Index intraday trade: NIFTY 50 / BANK NIFTY crossing Day H5 / L5 on 5-minute candles.

Levels in these tests: daily ranges newest-first 200 x5 then 400 x5 for NIFTY  -> ADR5 200, ADR10 300;
BANK NIFTY 600 x5 then 1000 x5 -> ADR5 600, ADR10 800.
NIFTY opens 26,000: H5 26,100  L5 25,900  H10 26,150  L10 25,850.
BANK NIFTY opens 60,000: H5 60,300  L5 59,700  H10 60,400  L10 59,600.
"""

from datetime import date, datetime, timedelta

import pytest

from app import index_trade as it
from app.fyers_service import IST, FyersAuthError

from .test_app import FakeService, client

WED = date(2026, 12, 2)
NIFTY, BANK = "NSE:NIFTY50-INDEX", "NSE:NIFTYBANK-INDEX"


def t(d: date, hh: int, mm: int, ss: int = 0) -> datetime:
    return datetime(d.year, d.month, d.day, hh, mm, ss, tzinfo=IST)


def ts(d: date, hh: int, mm: int) -> int:
    return int(t(d, hh, mm).timestamp())


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def daily(ranges_newest_first, end: date):
    """Daily candles for the weekdays before ``end``, with the given ranges."""
    out, d = [], end - timedelta(days=1)
    for r in ranges_newest_first:
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        out.append([int(t(d, 9, 15).timestamp()), 100, 100 + r, 100, 150, 1])
        d -= timedelta(days=1)
    return list(reversed(out))


class FakeMarket:
    def __init__(self, clock, session=WED):
        self.clock = clock
        self.session = session
        self.daily = {NIFTY: daily([200] * 5 + [400] * 5, session),
                      BANK: daily([600] * 5 + [1000] * 5, session)}
        self.opens = {NIFTY: 26000.0, BANK: 60000.0}
        self.closes: dict[str, list[float]] = {NIFTY: [], BANK: []}   # 5-min closes from 09:15
        self.calls: list[str] = []
        self.fail = False

    def history(self, symbol, resolution, date_from, date_to, wait=0):
        self.calls.append(f"{symbol.split(':')[1]}:{resolution}")
        if self.fail:
            return {"s": "error", "code": 500, "message": "history down"}
        if resolution == "D":
            return {"s": "ok", "candles": self.daily[symbol]}
        day = date.fromisoformat(date_from)
        if day != self.session:
            return {"s": "no_data", "candles": []}
        candles, prev = [], self.opens[symbol]
        now = self.clock().timestamp()
        for i, close in enumerate(self.closes[symbol]):
            start = ts(day, 9, 15) + i * 300
            if start > now:
                break                                   # not started yet
            candles.append([start, prev, max(prev, close), min(prev, close), close, 1000])
            prev = close
        return {"s": "ok" if candles else "no_data", "candles": candles}


def trader(tmp_path, now, session=WED):
    clock = Clock(now)
    market = FakeMarket(clock, session)
    return it.IndexTrader(market, tmp_path, now=clock), market


def run_at(tr, *times):
    for now in times:
        tr._now.now = now
        tr.run_once()


def events(tr, key=None):
    return [(e["key"], e["side"], datetime.fromtimestamp(e["t"], IST).strftime("%H:%M"), e["close"])
            for e in tr.day["events"] if key in (None, e["key"])]


# ------------------------------------------------------------------ crossing rule
def candles_from(closes, start=None, open_=100.0):
    start = start or ts(WED, 9, 15)
    out, prev = [], open_
    for i, c in enumerate(closes):
        out.append([start + i * 300, prev, max(prev, c), min(prev, c), c, 1])
        prev = c
    return out


def test_crossings_are_strict_and_repeatable():
    cs = candles_from([99, 101, 102, 100, 100.5, 101])           # level 100.5 above
    end = ts(WED, 9, 15) + 6 * 300
    got = [c[4] for c in it.crossings(cs, 100.5, "H5", end)]
    assert got == [101, 101]                                     # 100.5 is not "above"; re-cross counts
    assert [c[4] for c in it.crossings(candles_from([98, 99]), 99.5, "L5", end)] == [98]   # first candle counts
    assert it.crossings(cs, 100.5, "H5", ts(WED, 9, 20)) == []    # only completed candles up to last_end


# ------------------------------------------------------------------ live capture
def test_live_capture_of_h5_crossing(tmp_path):
    tr, m = trader(tmp_path, t(WED, 9, 30, 8))
    m.closes[NIFTY] = [26020, 26080, 26120, 26130]               # 4th candle (09:30) still forming
    m.closes[BANK] = [60010, 60050, 60100, 60150]
    tr.run_once()
    assert events(tr) == [("nifty", "H5", "09:25", 26120)]
    e = tr.day["events"][0]
    assert e["level"] == pytest.approx(26100) and e["live"] is True and e["past10"] is False
    lv = tr.day["levels"]["nifty"]
    assert (lv["h5"], lv["l5"], lv["h10"], lv["l10"]) == pytest.approx((26100, 25900, 26150, 25850))
    assert tr.day["levels"]["banknifty"]["h5"] == pytest.approx(60300)
    assert tr.status == "Live"


def test_next_runs_add_only_new_crossings(tmp_path):
    tr, m = trader(tmp_path, t(WED, 9, 30, 8))
    m.closes[NIFTY] = [26020, 26080, 26120, 26160, 26090, 26110, 25950, 25880]
    m.closes[BANK] = [60010, 59650, 59600, 59800, 59500, 60000, 60000, 60000]
    run_at(tr, t(WED, 9, 25, 8), t(WED, 9, 30, 8), t(WED, 9, 35, 8), t(WED, 9, 40, 8), t(WED, 9, 45, 8),
           t(WED, 9, 50, 8), t(WED, 9, 55, 8))
    assert events(tr, "nifty") == [("nifty", "H5", "09:25", 26120), ("nifty", "H5", "09:40", 26110),
                                   ("nifty", "L5", "09:50", 25880)]
    assert events(tr, "banknifty") == [("banknifty", "L5", "09:20", 59650), ("banknifty", "L5", "09:35", 59500)]
    assert all(e["live"] for e in tr.day["events"])


def test_h10_and_l10_tags(tmp_path):
    tr, m = trader(tmp_path, t(WED, 9, 25, 8))
    m.closes[NIFTY] = [26040, 26160]                             # straight through H5 and H10
    m.closes[BANK] = [59550, 59500]                              # below L5 and L10 on the first candle
    tr.run_once()
    by = {(e["key"], e["side"]): e for e in tr.day["events"]}
    assert by[("nifty", "H5")]["past10"] is True and by[("banknifty", "L5")]["past10"] is True


def test_daily_ranges_fetched_once_per_day(tmp_path):
    tr, m = trader(tmp_path, t(WED, 9, 25, 8))
    m.closes[NIFTY] = m.closes[BANK] = [1.0] * 70
    run_at(tr, t(WED, 9, 25, 8), t(WED, 9, 30, 8), t(WED, 9, 35, 8))
    assert m.calls.count("NIFTY50-INDEX:D") == 1 and m.calls.count("NIFTYBANK-INDEX:D") == 1
    assert m.calls.count("NIFTY50-INDEX:5") == 3                 # 2 calls per run after the first


# ------------------------------------------------------------------ restarts / missed time
def test_started_late_finds_earlier_crossings(tmp_path):
    tr, m = trader(tmp_path, t(WED, 11, 0, 3))
    m.closes[NIFTY] = [26020, 26080, 26120] + [26130] * 30
    m.closes[BANK] = [60000] * 33
    tr.run_once()
    e = tr.day["events"][0]
    assert events(tr) == [("nifty", "H5", "09:25", 26120)] and e["live"] is False
    row = tr.snapshot()["today"]["rows"][0]
    assert row["found"] == "11:00" and row["live"] is False


def test_restart_keeps_captures_and_does_not_duplicate(tmp_path):
    tr, m = trader(tmp_path, t(WED, 9, 30, 8))
    m.closes[NIFTY] = [26020, 26080, 26120, 26130]
    m.closes[BANK] = [60000] * 4
    tr.run_once()
    tr2, m2 = trader(tmp_path, t(WED, 9, 40, 8))
    assert events(tr2) == [("nifty", "H5", "09:25", 26120)]      # loaded from disk
    m2.closes = {NIFTY: [26020, 26080, 26120, 26130, 26140], BANK: [60000] * 5}
    tr2.run_once()
    assert events(tr2) == [("nifty", "H5", "09:25", 26120)] and tr2.day["events"][0]["live"] is True


def test_final_candle_only_judged_live(tmp_path):
    closes = [26000] * 74 + [26120]                              # 75th candle = 15:25-15:30 crosses
    tr, m = trader(tmp_path, t(WED, 15, 30, 8))
    m.closes[NIFTY], m.closes[BANK] = closes, [60000] * 75
    tr.run_once()
    assert events(tr) == [("nifty", "H5", "15:25", 26120)] and tr.day["final_live"] is True
    run_at(tr, t(WED, 16, 0))                                    # later run keeps the live capture
    assert events(tr) == [("nifty", "H5", "15:25", 26120)] and tr.day["notes"] == []

    late, m2 = trader(tmp_path / "late", t(WED, 16, 0))           # app not running at 15:30
    m2.closes[NIFTY], m2.closes[BANK] = closes, [60000] * 75
    late.run_once()
    assert events(late) == [] and "final candle" in late.day["notes"][0]
    assert late.status.startswith("Market closed")


# ------------------------------------------------------------------ no session / errors
def test_weekend_and_before_first_candle(tmp_path):
    tr, m = trader(tmp_path, t(date(2026, 12, 5), 11, 0))      # Saturday
    tr.run_once()
    assert m.calls == [] and tr.status == "Market closed (weekend)"
    run_at(tr, t(WED, 9, 19, 59))
    assert m.calls == [] and "Waiting for the first" in tr.status


def test_holiday(tmp_path):
    tr, m = trader(tmp_path, t(date(2026, 12, 3), 10, 0, 8))   # session data only exists for Wednesday
    tr.run_once()
    assert tr.day is None and tr.status == "No trading today (holiday)"
    assert not any((tmp_path / "index_trades").iterdir())


def test_not_enough_history_gives_a_note(tmp_path):
    tr, m = trader(tmp_path, t(WED, 9, 25, 8))
    m.daily[NIFTY] = m.daily[NIFTY][-3:]
    m.closes[NIFTY] = m.closes[BANK] = [26000, 26200]
    tr.run_once()
    assert "nifty" not in tr.day["levels"] and "banknifty" in tr.day["levels"]
    assert "fewer than 5" in tr.day["notes"][0]


def test_fyers_errors_do_not_crash(tmp_path):
    tr, m = trader(tmp_path, t(WED, 9, 25, 8))
    m.fail = True
    tr.run_once()
    assert tr.status.startswith("Run failed") and tr.day is None

    def no_login(*a, **k):
        raise FyersAuthError("Verify PIN: wrong pin\nmore")

    m.history = no_login
    tr.run_once()
    assert tr.status == "Waiting for Fyers login: Verify PIN: wrong pin"


# ------------------------------------------------------------------ schedule
@pytest.mark.parametrize("now, expected", [
    (t(WED, 8, 0), t(WED, 9, 20, 8)),
    (t(WED, 9, 22), t(WED, 9, 25, 8)),
    (t(WED, 9, 25, 8), t(WED, 9, 30, 8)),
    (t(WED, 15, 29), t(WED, 15, 30, 8)),
    (t(WED, 15, 31), t(date(2026, 12, 3), 9, 20, 8)),
    (t(date(2026, 12, 4), 16, 0), t(date(2026, 12, 7), 9, 20, 8)),        # Friday -> Monday
])
def test_schedule(tmp_path, now, expected):
    tr, _ = trader(tmp_path, now)
    assert tr._next_time(now) == expected


# ------------------------------------------------------------------ page data
def test_snapshot_move_since_capture_and_history(tmp_path):
    prev_day = date(2026, 12, 1)
    old, m0 = trader(tmp_path, t(prev_day, 15, 30, 8), session=prev_day)
    m0.closes[NIFTY], m0.closes[BANK] = [26000, 26120] + [26050] * 73, [60000] * 75
    old.run_once()

    tr, m = trader(tmp_path, t(WED, 9, 40, 8))
    m.closes[NIFTY] = [26020, 26120, 26180, 26200]               # H5 at 09:20, then +80
    m.closes[BANK] = [60000, 59650, 59600, 59500]                # L5 at 09:20, then 150 lower
    tr.run_once()
    snap = tr.snapshot()
    rows = {r["key"]: r for r in snap["today"]["rows"]}
    assert rows["nifty"]["move"] == pytest.approx(80) and rows["nifty"]["dist"] == pytest.approx(20)
    assert rows["banknifty"]["move"] == pytest.approx(150)       # down move = in the signal's direction
    assert rows["nifty"]["candle"] == "09:20–09:25" and rows["nifty"]["word"] == "above"
    nifty = snap["today"]["indices"][0]
    assert nifty["state"] == "Above H5" and nifty["as_of"] == "09:35" and nifty["high"] == 26200
    assert snap["today"]["session"] == "Wed 02 Dec 2026"
    assert [h["session"] for h in snap["history"]] == ["Tue 01 Dec 2026"]
    assert snap["history"][0]["rows"][0]["move"] == pytest.approx(-70)   # to that day's last close


def test_page_and_api(tmp_path):
    tr, m = trader(tmp_path, t(WED, 9, 30, 8))
    m.closes[NIFTY] = [26020, 26080, 26160, 26130]
    m.closes[BANK] = [60000] * 4
    tr.run_once()
    c = client(FakeService(), tmp_path, trader=tr)
    html = c.get("/intraday/index-trade").get_data(as_text=True)
    assert "Index intraday trade" in html and "Stocks H5 / L5" in html
    assert 'href="/intraday/index-trade" class="active"' in html
    assert "Crossed above H5" in html and "26,160.00" in html and "26,100.00" in html and ">H10<" in html
    assert "09:25–09:30" in html and "NIFTY 50" in html and "BANK NIFTY" in html
    assert "Above H5" in html                                    # NIFTY state card
    api = c.get("/api/intraday/index-trade").get_json()
    assert api["latest_end"] == ts(WED, 9, 30) and api["today"]["rows"][0]["close"] == 26160
    intraday = c.get("/intraday").get_data(as_text=True)
    assert 'href="/intraday" class="active"' in intraday and "Index intraday trade" in intraday


def test_empty_page(tmp_path):
    r = client(FakeService(), tmp_path).get("/intraday/index-trade")
    assert r.status_code == 200 and "Nothing captured yet" in r.get_data(as_text=True)
