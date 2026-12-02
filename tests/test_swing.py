"""Swing tab: Pine monthly zones on a daily chart, Nifty 500 near Month-H5 / Month-L5."""

from datetime import date, datetime, timedelta

import pytest

from app import swing as sw
from app.fyers_service import IST
from app.universe import Stock


def d2ts(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=IST).timestamp())


def month_days(y: int, m: int, last: int | None = None):
    d = date(y, m, 1)
    while d.month == m and (last is None or d.day <= last):
        if d.weekday() < 5:
            yield d
        d += timedelta(days=1)


# ---------------------------------------------------------------- Pine maths
def make_daily(month_ranges, cur_open=1000.0, session=date(2026, 11, 26)):
    """Daily candles for the 10 completed months before ``session`` with the given ranges
    (newest first), plus the current month up to ``session``."""
    candles = []
    months = [(2026, m) for m in range(1, 11)]                      # Jan..Oct 2026, oldest first
    for (y, m), rng in zip(months, list(reversed(month_ranges)), strict=True):
        days = list(month_days(y, m))
        for i, d in enumerate(days):
            lo, hi = 500.0, 500.0 + (rng if i == len(days) // 2 else rng / 2)   # one day sets the extremes
            candles.append([d.isoformat(), 500 + rng / 4, hi, lo, 500 + rng / 4])
    for i, d in enumerate(month_days(session.year, session.month, session.day)):
        o = cur_open if i == 0 else cur_open + 3
        candles.append([d.isoformat(), o, o + 30, o - 30, o + 1])
    return candles


def test_monthly_levels_match_pine_by_hand():
    # mr1..mr10 (newest first) = Oct, Sep, ... Jan
    ranges = [100, 120, 80, 60, 140, 200, 50, 70, 90, 110]
    lv = sw.monthly_levels(make_daily(ranges), date(2026, 11, 26))
    # amr_5 = (100+120+80+60+140)/5 = 100 -> Month-H5 = 1000 + 50, Month-L5 = 1000 - 50
    assert lv["open"] == 1000 and lv["amr5"] == 100 and lv["h5"] == 1050 and lv["l5"] == 950
    # amr_10 = 1020/10 = 102 -> Month-H10 = 1051, Month-L10 = 949
    assert lv["amr10"] == 102 and lv["h10"] == 1051 and lv["l10"] == 949


def test_month_open_is_first_trading_day_and_current_month_range_ignored():
    candles = make_daily([100] * 10)
    candles.append(["2026-11-27", 1500, 5000, 1, 1500])             # after the session: ignored
    lv = sw.monthly_levels(candles, date(2026, 11, 26))
    assert lv["open"] == 1000 and lv["amr5"] == 100                 # Nov's own range not used


def test_fewer_than_five_completed_months_gives_no_level():
    candles = [c for c in make_daily([100] * 10) if c[0] >= "2026-07-01"]   # Jul..Oct + Nov
    assert sw.monthly_levels(candles, date(2026, 11, 26)) is None
    candles = [c for c in make_daily([100] * 10) if c[0] >= "2026-06-01"]   # 5 completed months
    lv = sw.monthly_levels(candles, date(2026, 11, 26))
    assert lv["amr5"] == 100 and lv["amr10"] is None


def test_near_levels_within_half_percent_either_side():
    lv = {"h5": 1000.0, "l5": 900.0}
    assert sw.near_levels(1004.9, lv)[0]["zone"] == "Month-H5"       # +0.49% above
    assert sw.near_levels(995.1, lv)[0]["zone"] == "Month-H5"        # -0.49% below
    assert sw.near_levels(1005.0, lv) == []                          # exactly 0.5% -> not "less than"
    hit = sw.near_levels(897.0, lv)[0]
    assert hit["zone"] == "Month-L5" and round(hit["dist_pct"], 4) == round(-3 / 9, 4)
    assert sw.near_levels(None, lv) == [] and sw.near_levels(950, None) == []


# ---------------------------------------------------------------- full run
SESSION = date(2026, 11, 26)


class Clock:
    def __init__(self, dt):
        self.dt = dt

    def __call__(self):
        return self.dt


class FakeMarket:
    def __init__(self, closes, levels_ranges=None, sessions=None):
        self.closes = closes                     # fyers -> close
        self.ranges = levels_ranges or {}
        self.sessions = sessions or [SESSION - timedelta(days=1), SESSION]
        self.calls = {"D": 0, "quotes": 0}

    def history(self, symbol, resolution, date_from, date_to, wait=0):
        self.calls["D"] += 1
        if symbol == sw.INDEX_SYMBOL:
            return {"s": "ok", "candles": [[d2ts(d), 1, 1, 1, 1, 0] for d in self.sessions
                                           if d.isoformat() <= date_to]}
        if symbol not in self.closes:
            return {"s": "error", "code": -300, "message": "invalid symbol"}
        rows = make_daily(self.ranges.get(symbol, [100] * 10), session=date.fromisoformat(date_to))
        return {"s": "ok", "candles": [[d2ts(date.fromisoformat(c[0])), *c[1:5], 0] for c in rows
                                       if date_from <= c[0] <= date_to]}

    def quotes(self, symbols, wait=0):
        self.calls["quotes"] += -(-len(symbols) // 50)
        return {"s": "ok", "d": [{"n": s, "s": "ok", "v": {"lp": self.closes[s], "chp": 0.8}}
                                 for s in symbols if s in self.closes]}


def scanner(m, tmp_path, now):
    s = sw.SwingScanner(m, tmp_path, now=Clock(now), download_universe=False)
    s.stocks = [Stock(f[4:-3], f"{f[4:-3]} Ltd", "Financial Services") for f in m.closes] + \
               [Stock("GONE", "Delisted", "Realty")]
    s.universe_source = "test"
    return s


AFTER_CLOSE = datetime(2026, 11, 26, 16, 0, 30, tzinfo=IST)


def test_run_lists_stocks_near_month_levels(tmp_path):
    # All: open 1000, AMR5 100 -> Month-H5 1050, Month-L5 950
    m = FakeMarket({"NSE:NEARH-EQ": 1052.0, "NSE:NEARL-EQ": 948.0, "NSE:BELOWH-EQ": 1046.0,
                    "NSE:FAR-EQ": 1000.0})
    s = scanner(m, tmp_path, AFTER_CLOSE)
    s.run_once()
    snap = s.snapshot()
    assert snap["session"] == "26 Nov 2026" and snap["month"] == "Nov 2026"
    got = [(r["symbol"], r["zone"], r["side"]) for r in snap["rows"]]
    assert got == [("NEARH", "Month-H5", "above"), ("NEARL", "Month-L5", "below"),
                   ("BELOWH", "Month-H5", "below")]                 # sorted by |distance|
    r = snap["rows"][0]
    assert r["level"] == 1050 and r["close"] == 1052 and r["sector"] == "Financials"
    assert r["month_open"] == 1000 and round(r["dist_pct"], 4) == round(2 / 1050 * 100, 4)
    assert any("no monthly levels" in n for n in snap["notes"])     # GONE
    assert m.calls["quotes"] == 1


def test_levels_cached_for_the_month(tmp_path):
    m = FakeMarket({f"NSE:S{i}-EQ": 1000.0 for i in range(120)})
    s = scanner(m, tmp_path, AFTER_CLOSE)
    s.run_once()
    first = dict(m.calls)
    assert first["D"] == 1 + 121                                     # calendar + every stock once
    m.calls = {"D": 0, "quotes": 0}
    nxt = datetime(2026, 11, 27, 16, 0, 30, tzinfo=IST)
    m.sessions.append(date(2026, 11, 27))
    s2 = scanner(m, tmp_path, nxt)                                   # restart next day
    s2.cache["NSE:GONE-EQ"].pop("error", None)                       # (stop retrying the dead symbol)
    s2.run_once()
    assert m.calls == {"D": 1, "quotes": 3}                          # calendar + 3 quote batches only


def test_new_month_refetches_levels(tmp_path):
    m = FakeMarket({"NSE:A-EQ": 1000.0})
    s = scanner(m, tmp_path, AFTER_CLOSE)
    s.run_once()
    dec = date(2026, 12, 1)
    m.sessions.append(dec)
    s._now = Clock(datetime(2026, 12, 1, 16, 5, tzinfo=IST))
    m.calls = {"D": 0, "quotes": 0}
    s.run_once()
    assert m.calls["D"] == 1 + 2                                     # calendar + A + GONE
    assert s.cache["NSE:A-EQ"]["month"] == "2026-12"


def test_during_market_hours_uses_previous_session(tmp_path):
    m = FakeMarket({"NSE:A-EQ": 1049.0})
    s = scanner(m, tmp_path, datetime(2026, 11, 26, 11, 0, tzinfo=IST))
    s.run_once()
    assert s.snapshot()["session"] == "25 Nov 2026"
    assert s.request_run() is False                                  # no manual run in market hours


def test_results_survive_restart(tmp_path):
    m = FakeMarket({"NSE:NEARH-EQ": 1052.0})
    scanner(m, tmp_path, AFTER_CLOSE).run_once()
    s2 = scanner(m, tmp_path, AFTER_CLOSE)
    assert [r["symbol"] for r in s2.snapshot()["rows"]] == ["NEARH"] and s2.snapshot()["status"] == "Done"
    assert s2._due_now(AFTER_CLOSE) is False


@pytest.mark.parametrize("now,expected", [
    (datetime(2026, 11, 26, 10, 0, tzinfo=IST), datetime(2026, 11, 26, 16, 0, tzinfo=IST)),
    (datetime(2026, 11, 26, 16, 0, 1, tzinfo=IST), datetime(2026, 11, 27, 16, 0, tzinfo=IST)),
    (datetime(2026, 11, 27, 18, 0, tzinfo=IST), datetime(2026, 11, 30, 16, 0, tzinfo=IST)),   # Fri -> Mon
    (datetime(2026, 11, 28, 12, 0, tzinfo=IST), datetime(2026, 11, 30, 16, 0, tzinfo=IST)),   # Sat -> Mon
])
def test_schedule(now, expected, tmp_path):
    assert sw.SwingScanner(FakeMarket({}), tmp_path, now=Clock(now))._next_time(now) == expected


def test_due_at_startup(tmp_path):
    s = sw.SwingScanner(FakeMarket({}), tmp_path, now=Clock(AFTER_CLOSE))
    assert s._due_now(AFTER_CLOSE)                                   # no results yet
    s.result = {"generated_at": "2026-11-25T16:01:00+05:30"}
    assert s._due_now(AFTER_CLOSE)                                   # yesterday's only
    assert not s._due_now(datetime(2026, 11, 26, 12, 0, tzinfo=IST))  # before today's 16:00
    s.result = {"generated_at": "2026-11-27T16:01:00+05:30"}         # Friday's run
    assert not s._due_now(datetime(2026, 11, 29, 10, 0, tzinfo=IST))   # Sunday: nothing new


def test_errors_reported_not_raised(tmp_path):
    class Broken(FakeMarket):
        def history(self, *a, **k):
            raise RuntimeError("network down")
    s = scanner(Broken({}), tmp_path, AFTER_CLOSE)
    s.run_once()
    assert "Run failed" in s.snapshot()["status"] and not s.snapshot()["running"]
