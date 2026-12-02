"""H5/L5 scanner: Pine Script maths, 5-minute close logic, API budget, persistence."""

from datetime import date, datetime, timedelta

import pytest

from app import scanner as sc
from app.fyers_service import IST
from app.ratelimit import Limits, RateLimiter
from app.universe import Stock

SESSION = date(2026, 11, 26)          # Thursday
PREV_DAYS = [date(2026, 11, d) for d in (13, 16, 17, 18, 19, 20, 23, 24, 25)]  # 9 completed sessions


def ts(d: date, h: int, m: int) -> int:
    return int(datetime(d.year, d.month, d.day, h, m, tzinfo=IST).timestamp())


# ---------------------------------------------------------------- Pine maths
def test_levels_match_pine_script_by_hand():
    # ranges newest first: r1..r10
    ranges = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
    lv = sc.compute_levels(1000.0, ranges)
    # adr_5 = (10+20+30+40+50)/5 = 30 ; H5 = 1000 + 15 ; L5 = 1000 - 15
    assert lv["adr5"] == 30 and lv["h5"] == 1015 and lv["l5"] == 985
    # adr_10 = 550/10 = 55 ; H10 = 1027.5 ; L10 = 972.5
    assert lv["adr10"] == 55 and lv["h10"] == 1027.5 and lv["l10"] == 972.5


def test_levels_need_five_completed_days():
    assert sc.compute_levels(1000.0, [10, 20, 30, 40]) is None       # Pine: r5 = na -> no line
    assert sc.compute_levels(None, [10] * 5) is None
    lv = sc.compute_levels(1000.0, [10] * 7)
    assert lv["h5"] == 1005 and lv["h10"] is None


def test_latest_cross_is_a_crossover_of_the_latest_candle():
    last_end = ts(SESSION, 9, 35)
    base = [
        [ts(SESSION, 9, 15), 100, 106, 99, 104, 1],    # wick above 105, close below
        [ts(SESSION, 9, 20), 104, 105.5, 103, 105, 1],  # close == level -> not above
        [ts(SESSION, 9, 25), 105, 107, 104, 106, 1],  # crosses above        <- latest at 09:30
        [ts(SESSION, 9, 30), 106, 108, 105, 107, 1],  # still forming at 09:30 -> ignored
    ]
    hit, beyond, c = sc.latest_cross(base, 105, "H5", ts(SESSION, 9, 30))
    assert hit and beyond and c[0] == ts(SESSION, 9, 25)
    hit, beyond, _ = sc.latest_cross(base, 105, "H5", last_end)    # 09:30 candle: already above
    assert not hit and beyond
    hit, beyond, _ = sc.latest_cross(base, 105, "H5", ts(SESSION, 9, 25))  # 09:20 close == level
    assert not hit and beyond is False


def test_latest_cross_first_candle_and_crossunder():
    first = [[ts(SESSION, 9, 15), 100, 101, 94, 95, 1]]
    assert sc.latest_cross(first, 96, "L5", ts(SESSION, 9, 20))[0]           # first candle closes below
    two = first + [[ts(SESSION, 9, 20), 95, 96, 93, 94, 1]]
    assert not sc.latest_cross(two, 96, "L5", ts(SESSION, 9, 25))[0]         # already below
    gap = [[ts(SESSION, 9, 15), 100, 101, 94, 95, 1]]                        # no 09:20 candle
    assert sc.latest_cross(gap, 96, "L5", ts(SESSION, 9, 25)) == (False, True, None)


# ---------------------------------------------------------------- simulated market
class Clock:
    def __init__(self, dt):
        self.dt = dt

    def __call__(self):
        return self.dt


class FakeMarket:
    """Daily + 5-min candles and quotes for a handful of stocks, Fyers-shaped."""

    def __init__(self, session=SESSION, trading_days=None):
        self.session = session
        self.trading_days = trading_days or PREV_DAYS + [session]
        self.calls = {"quotes": 0, "D": 0, "5": 0}
        self.five_min_requests = []
        self.stocks = {}   # fyers -> dict(open, ranges(list oldest->newest), candles5)

    def add(self, fyers, day_open, ranges_oldest_first, candles5):
        self.stocks[fyers] = {"open": day_open, "ranges": ranges_oldest_first, "c5": candles5}

    # --- FyersService surface used by the scanner
    def history(self, symbol, resolution, date_from, date_to, wait=0):
        self.calls[resolution] += 1
        if symbol == sc.INDEX_SYMBOL:
            days = [d for d in self.trading_days if d.isoformat() <= date_to]
            return {"s": "ok", "candles": [[ts(d, 9, 15) - 9 * 3600, 1, 1, 1, 1, 0] for d in days]}
        st = self.stocks.get(symbol)
        if st is None:
            return {"s": "error", "code": -300, "message": "invalid symbol"}
        if resolution == "D":
            days = [d for d in self.trading_days if d < self.session]
            ranges = st["ranges"][-len(days):]
            candles = []
            for d, r in zip(days[-len(ranges):], ranges, strict=True):
                candles.append([ts(d, 0, 0), 500, 500 + r, 500, 500 + r / 2, 0])
            if self.session.isoformat() <= date_to and st["c5"]:
                c5 = st["c5"]
                candles.append([ts(self.session, 0, 0), st["open"], max(c[2] for c in c5),
                                min(c[3] for c in c5), c5[-1][4], 0])
            return {"s": "ok", "candles": candles}
        self.five_min_requests.append(symbol)
        return {"s": "ok", "candles": [list(c) for c in st["c5"]]}

    def quotes(self, symbols, wait=0):
        self.calls["quotes"] += -(-len(symbols) // 50)
        d = []
        for s in symbols:
            st = self.stocks.get(s)
            if not st or not st["c5"]:
                continue
            c5 = st["c5"]
            d.append({"n": s, "s": "ok", "v": {"open_price": st["open"], "lp": c5[-1][4],
                                               "high_price": max(c[2] for c in c5),
                                               "low_price": min(c[3] for c in c5), "chp": 1.0}})
        return {"s": "ok", "d": d}


def candles(points, start=(9, 15)):
    """points: list of (open, high, low, close) for consecutive 5-min candles."""
    t0 = ts(SESSION, *start)
    return [[t0 + i * 300, o, h, lo, c, 1000] for i, (o, h, lo, c) in enumerate(points)]


# Every stock: open 1000, last 5 daily ranges = 20 -> ADR5 20 -> H5 1010, L5 990
FLAT = [20] * 9


def market_10_35():
    """Open 1000, ADR5 20 -> H5 1010, L5 990. Latest completed candle: 10:30-10:35."""
    m = FakeMarket()
    # XUP: below H5 all morning, the 10:30 candle closes above -> Day H5
    m.add("NSE:XUP-EQ", 1000, FLAT, candles([(1000, 1006, 999, 1005)] * 15 + [(1005, 1013, 1004, 1012)]))
    # ABOVE: crossed at 10:00 and has stayed above -> not a crossing now
    m.add("NSE:ABOVE-EQ", 1000, FLAT, candles([(1000, 1004, 999, 1003)] * 9 + [(1003, 1022, 1002, 1020)] * 7))
    # XDOWN: the 10:30 candle closes below L5 -> Day L5
    m.add("NSE:XDOWN-EQ", 1000, FLAT, candles([(1000, 1001, 995, 996)] * 15 + [(996, 997, 985, 987)]))
    # WICK: pierced H5 at 09:40 but closed back below; now well below
    m.add("NSE:WICK-EQ", 1000, FLAT, candles([(1000, 1003, 999, 1002)] * 5 + [(1002, 1012, 1001, 1003)]
                                             + [(1003, 1004, 996, 997)] * 10))
    # QUIET: never reaches either level -> its candles must never be requested
    m.add("NSE:QUIET-EQ", 1000, FLAT, candles([(1000, 1005, 995, 1001)] * 16))
    # NEW: listed 4 days ago -> no Pine levels
    m.add("NSE:NEW-EQ", 1000, [20] * 4, candles([(1000, 1005, 995, 1001)] * 16))
    return m


def make_scanner(m, tmp_path, now):
    s = sc.Scanner(m, tmp_path, now=Clock(now), download_universe=False)
    s.stocks = [Stock(f.split(":")[1].rsplit("-", 1)[0], f, "Information Technology") for f in m.stocks]
    s.universe_source = "test"
    return s


def live_at(h, m):
    return datetime(2026, 11, 26, h, m, 8, tzinfo=IST)


def add_candle(m, fyers, o, h, lo, c):
    c5 = m.stocks[fyers]["c5"]
    c5.append([c5[-1][0] + 300, o, h, lo, c, 1])


def flat_next(m, *skip):
    for f, st in m.stocks.items():
        if f not in skip:
            last = st["c5"][-1][4]
            add_candle(m, f, last, last, last, last)


def test_live_scan_lists_only_latest_crossings(tmp_path, monkeypatch):
    monkeypatch.setattr(sc.time, "time", lambda: live_at(10, 35).timestamp())
    m = market_10_35()
    s = make_scanner(m, tmp_path, live_at(10, 35))
    s.run_once()
    snap = s.snapshot()

    assert snap["window"] == "10:30–10:35"
    assert [r["symbol"] for r in snap["H5"]] == ["XUP"]            # ABOVE crossed long ago -> not listed
    xup = snap["H5"][0]
    assert xup["candle"] == "10:30" and xup["level"] == 1010 and xup["close"] == 1012
    assert round(xup["dist_pct"], 3) == round(2 / 1010 * 100, 3)
    assert xup["sector"] == "IT" and xup["industry"] == "Information Technology"
    assert [r["symbol"] for r in snap["L5"]] == ["XDOWN"]
    assert "NSE:QUIET-EQ" not in m.five_min_requests and "NSE:WICK-EQ" not in m.five_min_requests
    assert snap["levels_count"] == 5 and any("no levels" in n for n in snap["notes"])


def test_lists_are_replaced_every_candle(tmp_path, monkeypatch):
    clock = {"t": live_at(10, 35).timestamp()}
    monkeypatch.setattr(sc.time, "time", lambda: clock["t"])
    m = market_10_35()
    s = make_scanner(m, tmp_path, live_at(10, 35))
    s.run_once()
    m.five_min_requests.clear()

    # 10:35 candle: XUP and ABOVE stay above, WICK crosses above, XDOWN stays below
    add_candle(m, "NSE:WICK-EQ", 997, 1014, 996, 1013)
    flat_next(m, "NSE:WICK-EQ")
    s._now = Clock(live_at(10, 40))
    clock["t"] = live_at(10, 40).timestamp()
    s.run_once()
    snap = s.snapshot()
    assert snap["window"] == "10:35–10:40"
    assert [r["symbol"] for r in snap["H5"]] == ["WICK"]           # XUP dropped: no new crossing
    assert snap["L5"] == []
    # Known to be above already -> no candle request for XUP / ABOVE / XDOWN
    assert m.five_min_requests == ["NSE:WICK-EQ"]

    # 10:40 candle: XUP falls back below, 10:45 candle crosses above again -> listed again
    add_candle(m, "NSE:XUP-EQ", 1012, 1012, 1000, 1001)
    flat_next(m, "NSE:XUP-EQ")
    s._now = Clock(live_at(10, 45))
    clock["t"] = live_at(10, 45).timestamp()
    s.run_once()
    assert s.snapshot()["H5"] == []
    add_candle(m, "NSE:XUP-EQ", 1001, 1016, 1000, 1015)
    flat_next(m, "NSE:XUP-EQ")
    s._now = Clock(live_at(10, 50))
    clock["t"] = live_at(10, 50).timestamp()
    s.run_once()
    h5 = s.snapshot()["H5"]
    assert [r["symbol"] for r in h5] == ["XUP"] and h5[0]["earlier_crossings"] == 1


def test_restart_keeps_results_and_does_not_refetch(tmp_path, monkeypatch):
    monkeypatch.setattr(sc.time, "time", lambda: live_at(10, 35).timestamp())
    m = market_10_35()
    make_scanner(m, tmp_path, live_at(10, 35)).run_once()
    assert m.calls["D"] == 1 + 6                 # calendar + 6 stocks on the first run

    m2 = market_10_35()
    s2 = make_scanner(m2, tmp_path, live_at(10, 35))
    s2.run_once()
    assert m2.calls["D"] == 1                    # only the trading-calendar call
    assert m2.five_min_requests == []            # this candle was already decided
    assert [r["symbol"] for r in s2.snapshot()["H5"]] == ["XUP"]


def test_old_result_files_are_ignored(tmp_path, monkeypatch):
    monkeypatch.setattr(sc.time, "time", lambda: live_at(10, 35).timestamp())
    (tmp_path / "scans").mkdir()
    (tmp_path / "scans" / "2026-11-26.json").write_text(
        '{"track": {"H5": {"NSE:QUIET-EQ": {"checked_upto": 9999999999, "hit": {"t": 1}}}}}')
    m = market_10_35()
    s = make_scanner(m, tmp_path, live_at(10, 35))
    s.run_once()
    assert [r["symbol"] for r in s.snapshot()["H5"]] == ["XUP"]


def test_api_budget_per_live_scan(tmp_path, monkeypatch):
    monkeypatch.setattr(sc.time, "time", lambda: live_at(10, 35).timestamp())
    m = market_10_35()
    for i in range(194):  # pad to 200 with quiet stocks
        m.add(f"NSE:Q{i}-EQ", 1000, FLAT, candles([(1000, 1005, 995, 1001)] * 16))
    s = make_scanner(m, tmp_path, live_at(10, 35))
    s.run_once()
    assert m.calls["quotes"] == 4                # 200 symbols in batches of 50
    assert sorted(m.five_min_requests) == ["NSE:ABOVE-EQ", "NSE:XDOWN-EQ", "NSE:XUP-EQ"]


def full_day(m, f, closes_by_time=None):
    """Extend a stock flat to the 15:25 candle (75 candles)."""
    st = m.stocks[f]
    while st["c5"][-1][0] < ts(SESSION, 15, 25):
        last = st["c5"][-1][4]
        add_candle(m, f, last, last, last, last)


def gmr_market(official_close_in_last_candle: bool):
    """GMRAIRPORT on 26 Nov: L5 = 990 here. It dipped below L5 around 13:55, recovered,
    and the 15:25 candle really closed ABOVE L5 (1002). After the close, Fyers' data for
    that candle carries the official closing price (989), which is below L5."""
    m = FakeMarket()
    pts = ([(1000, 1001, 999, 1000)] * 55 + [(1000, 1000, 985, 987)] + [(987, 995, 986, 994)] * 18
           + [(994, 1003, 993, 1002)])                     # 75 candles, last = 15:25
    m.add("NSE:GMRAIRPORT-EQ", 1000, FLAT, candles(pts))
    if official_close_in_last_candle:
        last = m.stocks["NSE:GMRAIRPORT-EQ"]["c5"][-1]
        last[4] = 989.0                                 # official close leaks into the last candle
        last[3] = min(last[3], 989.0)
    return m


def test_gmrairport_final_candle_not_misreported_after_close(tmp_path, monkeypatch):
    """The reported bug: app started after the close listed GMRAIRPORT in Day L5."""
    after_close = datetime(2026, 11, 26, 17, 13, 31, tzinfo=IST)
    monkeypatch.setattr(sc.time, "time", lambda: after_close.timestamp())
    m = gmr_market(official_close_in_last_candle=True)
    s = make_scanner(m, tmp_path, after_close)
    s.run_once()
    snap = s.snapshot()
    assert snap["L5"] == []                                       # no false crossing
    assert snap["window"] == "15:20–15:25"                        # last verifiable candle
    assert any("15:25–15:30" in n and "closing price" in n for n in snap["notes"])


def test_final_candle_judged_live_at_1530_and_kept_after_close(tmp_path, monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(sc.time, "time", lambda: clock["t"])
    m = market_10_35()
    for f in list(m.stocks):
        full_day(m, f)
    # LATE crosses below L5 in the final candle (real last trade)
    m.add("NSE:LATE-EQ", 1000, FLAT, candles([(1000, 1001, 995, 996)] * 74 + [(996, 997, 985, 986)]))
    live_1530 = datetime(2026, 11, 26, 15, 30, 8, tzinfo=IST)
    s = make_scanner(m, tmp_path, live_1530)
    clock["t"] = live_1530.timestamp()
    s.run_once()
    snap = s.snapshot()
    assert snap["window"] == "15:25–15:30" and [r["symbol"] for r in snap["L5"]] == ["LATE"]

    # 15:36 run: the final candle's data now carries the official close - must not be re-judged
    m.stocks["NSE:LATE-EQ"]["c5"][-1][4] = 1001.0
    m.five_min_requests.clear()
    after = datetime(2026, 11, 26, 15, 36, tzinfo=IST)
    s._now = Clock(after)
    clock["t"] = after.timestamp()
    s.run_once()
    snap = s.snapshot()
    assert snap["window"] == "15:25–15:30" and [r["symbol"] for r in snap["L5"]] == ["LATE"]
    assert m.five_min_requests == [] and not snap["live"]
    assert not any("can't be verified" in n for n in snap["notes"])


def test_catch_up_after_close_uses_candles_not_official_close(tmp_path, monkeypatch):
    """A stock whose official close is below L5 but whose 15:20 candle closed above it
    must not be listed for the 15:20-15:25 window; one that really crossed then is."""
    after_close = datetime(2026, 11, 26, 18, 0, tzinfo=IST)
    monkeypatch.setattr(sc.time, "time", lambda: after_close.timestamp())
    m = FakeMarket()
    m.add("NSE:REAL-EQ", 1000, FLAT, candles([(1000, 1001, 995, 996)] * 73 + [(996, 997, 985, 986)]
                                             + [(986, 990, 984, 987)]))   # crossed below in 15:20 candle
    m.add("NSE:OFFCL-EQ", 1000, FLAT, candles([(1000, 1001, 995, 996)] * 74 + [(996, 997, 985, 986)]))
    s = make_scanner(m, tmp_path, after_close)
    s.run_once()
    snap = s.snapshot()
    assert snap["window"] == "15:20–15:25"
    assert [r["symbol"] for r in snap["L5"]] == ["REAL"]
    assert m.calls["quotes"] == 0
    before = dict(m.calls)
    s.run_once()                                                  # final -> nothing more to do
    assert m.calls == before


def test_duplicate_and_unsorted_candles():
    base = candles([(1000, 1001, 999, 1000)] * 4 + [(1000, 1012, 999, 1011)])   # 09:15..09:35
    messy = [base[4], base[0], base[2], base[1], base[3], list(base[0])]         # shuffled + dup 09:15
    hit, beyond, c = sc.latest_cross(messy, 1010, "H5", ts(SESSION, 9, 40))
    assert hit and c[0] == ts(SESSION, 9, 35)
    clean = sc.clean_candles(messy, ts(SESSION, 9, 40))
    assert [c[0] for c in clean] == sorted({c[0] for c in base})


def test_holiday_shows_last_session(tmp_path, monkeypatch):
    holiday = datetime(2026, 11, 27, 11, 0, tzinfo=IST)  # Friday, market shut
    monkeypatch.setattr(sc.time, "time", lambda: holiday.timestamp())
    m = market_10_35()
    s = make_scanner(m, tmp_path, holiday)
    s.run_once()
    snap = s.snapshot()
    assert snap["session"] == "26 Nov 2026" and not snap["live"]
    assert snap["window"] == "15:20–15:25"       # app wasn't running at 15:30


def test_before_first_candle_waits(tmp_path, monkeypatch):
    early = datetime(2026, 11, 26, 9, 17, tzinfo=IST)
    monkeypatch.setattr(sc.time, "time", lambda: early.timestamp())
    m = market_10_35()
    s = make_scanner(m, tmp_path, early)
    s.run_once()
    assert "09:20" in s.snapshot()["status"] and m.calls["quotes"] == 0


def test_scan_errors_dont_crash(tmp_path):
    class Broken(FakeMarket):
        def history(self, *a, **k):
            raise RuntimeError("network down")
    s = make_scanner(Broken(), tmp_path, live_at(10, 35))
    s.run_once()
    assert "Scan failed" in s.snapshot()["status"]


def test_full_day_random_walk_matches_brute_force(tmp_path, monkeypatch):
    """Run the scanner after every candle of a simulated day; each scan's lists must equal
    a brute-force ta.crossover / ta.crossunder over the complete candles."""
    import random
    rng = random.Random(42)
    full = FakeMarket()
    for i in range(40):
        price, pts = 1000.0, []
        for _ in range(75):                      # 09:15 ... 15:25
            o = price
            price += rng.gauss(0, 3.2)           # hovers around H5 1010 / L5 990
            pts.append((o, max(o, price) + 1, min(o, price) - 1, round(price, 2)))
        full.add(f"NSE:R{i}-EQ", 1000, FLAT, candles(pts))

    live = FakeMarket()
    for f in full.stocks:
        live.add(f, 1000, FLAT, [])
    clock = {"t": 0.0}
    monkeypatch.setattr(sc.time, "time", lambda: clock["t"])
    s = make_scanner(live, tmp_path, live_at(9, 20))
    mismatches, total_hits = [], 0
    for k in range(1, 76):
        end = ts(SESSION, 9, 15) + k * 300
        for f, st in full.stocks.items():
            live.stocks[f]["c5"] = st["c5"][:k]
        now = datetime.fromtimestamp(end + 8, IST)
        s._now = Clock(now)
        clock["t"] = now.timestamp()
        s.run_once()
        snap = s.snapshot()
        for side, level in (("H5", 1010), ("L5", 990)):
            expect = set()
            for f, st in full.stocks.items():
                closes = [c[4] for c in st["c5"][:k]]
                cur = closes[-1] > level if side == "H5" else closes[-1] < level
                prev = (closes[-2] > level if side == "H5" else closes[-2] < level) if k > 1 else False
                if cur and not prev:
                    expect.add(f.split(":")[1][:-3])
            got = {r["symbol"] for r in snap[side]}
            total_hits += len(expect)
            if got != expect:
                mismatches.append((k, side, sorted(expect - got), sorted(got - expect)))
    assert not mismatches, mismatches[:5]
    assert total_hits > 30                       # the walk really does cross the levels
    fetches = live.calls["5"]
    print(f"\n{total_hits} crossings over the day, {fetches} candle requests for 40 stocks x 75 scans")
    assert fetches < 40 * 75 * 0.25, fetches     # far fewer than fetching every stock every scan


# ---------------------------------------------------------------- schedule
@pytest.mark.parametrize("now,expected", [
    (datetime(2026, 11, 26, 8, 0, tzinfo=IST), datetime(2026, 11, 26, 8, 55, tzinfo=IST)),
    (datetime(2026, 11, 26, 9, 10, tzinfo=IST), datetime(2026, 11, 26, 9, 20, 8, tzinfo=IST)),
    (datetime(2026, 11, 26, 10, 31, 0, tzinfo=IST), datetime(2026, 11, 26, 10, 35, 8, tzinfo=IST)),
    (datetime(2026, 11, 26, 10, 35, 8, tzinfo=IST), datetime(2026, 11, 26, 10, 40, 8, tzinfo=IST)),
    (datetime(2026, 11, 26, 15, 27, tzinfo=IST), datetime(2026, 11, 26, 15, 30, 8, tzinfo=IST)),
    (datetime(2026, 11, 26, 15, 31, tzinfo=IST), datetime(2026, 11, 26, 15, 36, tzinfo=IST)),
    (datetime(2026, 11, 26, 16, 0, tzinfo=IST), datetime(2026, 11, 27, 8, 55, tzinfo=IST)),
    (datetime(2026, 11, 28, 10, 0, tzinfo=IST), datetime(2026, 11, 30, 8, 55, tzinfo=IST)),  # Sat -> Mon
])
def test_schedule(now, expected, tmp_path):
    s = sc.Scanner(FakeMarket(), tmp_path, now=Clock(now), download_universe=False)
    s.trading_days = PREV_DAYS + [SESSION]
    assert s._next_run(now) == expected


# ---------------------------------------------------------------- rate limiter
def test_rate_limiter_per_minute_and_daily(tmp_path):
    t = {"now": 0.0}
    lim = RateLimiter("data", Limits(per_second=4, per_minute=10, per_day=12),
                      tmp_path / "usage.json", clock=lambda: t["now"], wall=lambda: 1_800_000_000)
    for i in range(10):
        t["now"] = i * 0.3                       # 3.3/s -> under per-second cap
        assert lim.acquire(timeout=0)
    assert not lim.acquire(timeout=0)            # 11th inside the same minute: blocked
    assert 55 < lim.wait_time() <= 60
    t["now"] = 61
    assert lim.acquire(timeout=0) and lim.acquire(timeout=0)
    t["now"] = 200
    assert not lim.acquire(timeout=0) and lim.wait_time() == float("inf")   # daily budget used
    again = RateLimiter("data", Limits(4, 10, 12), tmp_path / "usage.json",
                        clock=lambda: 0, wall=lambda: 1_800_000_000)
    assert again.usage()["used_today"] == 12     # survives restarts


def test_rate_limiter_per_second(tmp_path):
    t = {"now": 100.0}
    lim = RateLimiter("data", Limits(4, 100, 1000), None, clock=lambda: t["now"])
    assert all(lim.acquire(timeout=0) for _ in range(4))
    assert not lim.acquire(timeout=0)
    t["now"] += 1.0
    assert lim.acquire(timeout=0)


def test_429_pauses_calls(tmp_path):
    t = {"now": 0.0}
    lim = RateLimiter("data", Limits(4, 40, 1000), None, clock=lambda: t["now"])
    lim.report_rate_limited()
    assert not lim.acquire(timeout=0)
    t["now"] = 66
    assert lim.acquire(timeout=0)


def test_bundled_nifty200_list():
    from app import universe
    stocks = universe.parse(universe.BUNDLED.read_text(encoding="utf-8"))
    assert len(stocks) == 200 and len({s.symbol for s in stocks}) == 200
    mm = next(s for s in stocks if s.symbol == "M&M")
    assert mm.fyers == "NSE:M&M-EQ"


_ = timedelta  # keep import for readers adjusting tests
