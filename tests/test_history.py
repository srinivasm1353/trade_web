"""History -> Nifty Weekly: series calendar, capture rules, missed/late cases, persistence and the page.

Calendar (2026): Tue 24 Nov expiry -> series day one Wed 25 Nov -> expiry Tue 01 Dec ->
day one Wed 02 Dec -> expiry Tue 08 Dec -> ...  Tests start "today" on Mon 30 Nov.
"""

from datetime import date, datetime, timedelta

import pytest

from app import history as h
from app.fyers_service import IST, FyersAuthError

from .test_app import FakeService, client

D = date
SUN, MON, TUE, WED, THU = D(2026, 11, 29), D(2026, 11, 30), D(2026, 12, 1), D(2026, 12, 2), D(2026, 12, 3)


def t(d: date, hh: int, mm: int, ss: int = 0) -> datetime:
    return datetime(d.year, d.month, d.day, hh, mm, ss, tzinfo=IST)


def sym(expiry: date, strike: int, side: str, prefix: str = "NIFTY") -> str:
    return f"NSE:{prefix}{expiry:%y%m%d}{strike}{side}"


PE_SYM, CE_SYM = sym(TUE, 25000, "PE"), sym(TUE, 26000, "CE")


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


CAL_START, CAL_END = D(2026, 10, 1), D(2027, 3, 31)


def weekdays(start=CAL_START, end=CAL_END, holidays=()):
    out, d = set(), start
    while d <= end:
        if d.weekday() < 5 and d not in holidays:
            out.add(d)
        d += timedelta(days=1)
    return out


class FakeMarket:
    """Fyers stand-in following NSE's rules: expiry on the (weekly or last-of-month) Tuesday,
    or the trading day before it."""

    def __init__(self, clock, holidays=(), product=h.NIFTY_WEEKLY, prefix="NIFTY"):
        self.clock = clock
        self.product, self.prefix = product, prefix
        self.trading = weekdays(holidays=holidays)
        self.peaks = (25000, 26000)                   # strikes with the highest PE / CE OI
        self.ltp = (89.7, 60.25)
        self.quote: dict[str, float] = {}
        self.minute: dict[tuple[str, date], dict[str, float]] = {}   # (symbol, day) -> {"HH:MM": close}
        self.calls: list[str] = []
        self.fail: set[str] = set()

    def expiries(self):
        cycle = self.product.cycle
        out, anchor = [], cycle.anchor_of(D(2026, 10, 6))
        while anchor < CAL_END:
            e = cycle.expiry(anchor, self.trading)
            if e:
                out.append(e)
            anchor = cycle.shift(anchor, 1)
        return out

    def optionchain(self, symbol, strikecount=50, wait=0):
        self.calls.append("optionchain")
        assert symbol == self.product.index
        if "chain" in self.fail:
            return {"s": "error", "code": 500, "message": "chain down"}
        today = self.clock().date()
        exps = [e for e in self.expiries() if e >= today]
        rows = [{"strike_price": -1, "option_type": "", "symbol": self.product.index, "ltp": 25600.0}]
        for strike in range(24500, 26550, 50):
            for side, peak, ltp in (("PE", self.peaks[0], self.ltp[0]), ("CE", self.peaks[1], self.ltp[1])):
                rows.append({"strike_price": strike, "option_type": side,
                             "symbol": sym(exps[0], strike, side, self.prefix),
                             "oi": 9_000_000 if strike == peak else 1_000_000, "oich": 120_000,
                             "ltp": ltp if strike == peak else 10.0})
        return {"s": "ok", "code": 200, "data": {
            "callOi": 1.0e8, "putOi": 0.9e8, "optionsChain": rows,
            "expiryData": [{"date": e.strftime("%d-%m-%Y"), "expiry_flag": "W"} for e in exps[:3]]}}

    def quotes(self, symbols, wait=0):
        self.calls.append("quotes")
        if "quotes" in self.fail:
            return {"s": "error", "code": 500, "message": "quotes down"}
        return {"s": "ok", "d": [{"n": s, "s": "ok", "v": {"lp": self.quote.get(s, 1.0)}} for s in symbols]}

    def history(self, symbol, resolution, date_from, date_to, wait=0):
        self.calls.append(f"history:{resolution}")
        if "history" in self.fail:
            return {"s": "error", "code": 500, "message": "history down"}
        start, end = D.fromisoformat(date_from), D.fromisoformat(date_to)
        candles = []
        if resolution in ("D", "5"):
            for d in sorted(self.trading):
                if start <= d <= end and d <= self.clock().date():
                    candles.append([int(t(d, 9, 15).timestamp()), 1, 2, 0.5, 1.5, 100])
        else:
            for hhmm, close in self.minute.get((symbol, start), {}).items():
                hh, mm = map(int, hhmm.split(":"))
                candles.append([int(t(start, hh, mm).timestamp()), close, close, close, close, 10])
        return {"s": "ok" if candles else "no_data", "candles": candles}


def weekly(tmp_path, now, holidays=()):
    clock = Clock(now)
    market = FakeMarket(clock, holidays)
    return h.NiftyWeekly(market, tmp_path, now=clock), market


def run_at(w, *times):
    for now in times:
        w._now.now = now
        w.tick()


def closed_record(expiry: date, day_one: date) -> dict:
    rec = h.NiftyWeekly._base(expiry, day_one, "closed")
    rec.update({"entry": {"at": t(day_one, 10, 30).isoformat(), "late": False, "source": "live"},
                "exit": {"at": t(expiry, 14, 30).isoformat(), "late": False, "source": "live"},
                "pe": {"symbol": sym(expiry, 25000, "PE"), "strike": 25000, "entry": 80.0, "exit": 2.0},
                "ce": {"symbol": sym(expiry, 26000, "CE"), "strike": 26000, "entry": 50.0, "exit": 0.5}})
    return rec


# ------------------------------------------------------------------ series calendar
def test_expiry_is_tuesday_or_the_trading_day_before():
    assert h.series_expiry(D(2026, 12, 8), weekdays()) == D(2026, 12, 8)
    assert h.series_expiry(D(2026, 12, 8), weekdays(holidays={D(2026, 12, 8)})) == D(2026, 12, 7)
    both = weekdays(holidays={D(2026, 12, 7), D(2026, 12, 8)})
    assert h.series_expiry(D(2026, 12, 8), both) == D(2026, 12, 4)       # Mon + Tue holidays -> Friday


def test_day_one_is_first_trading_day_after_previous_expiry():
    assert h.day_one_of(D(2026, 12, 8), weekdays()) == D(2026, 12, 2)    # Wednesday
    assert h.day_one_of(D(2026, 12, 8), weekdays(holidays={WED})) == THU
    # Tue 08 Dec holiday: that expiry is Mon 07 Dec and the next series starts Wed 09 Dec
    hol = weekdays(holidays={D(2026, 12, 8)})
    assert h.day_one_of(D(2026, 12, 7), hol) == WED
    assert h.day_one_of(D(2026, 12, 15), hol) == D(2026, 12, 9)
    assert h.tuesday_of(D(2026, 12, 7)) == D(2026, 12, 8)                # Monday expiry belongs to Tuesday


def test_price_at_uses_close_of_candle_ending_at_the_minute():
    resp = {"s": "ok", "candles": [[int(t(MON, 10, m).timestamp()), 0, 0, 0, 100 + m, 1] for m in range(25, 35)]}
    assert h.price_at(resp, t(MON, 10, 30)) == 129          # 10:29 candle closes at 10:30
    sparse = {"s": "ok", "candles": [[int(t(MON, 10, 32).timestamp()), 77, 0, 0, 78, 1]]}
    assert h.price_at(sparse, t(MON, 10, 30)) == 77           # nothing before: next candle's open
    assert h.price_at({"s": "ok", "candles": []}, t(MON, 10, 30)) is None
    stale = {"s": "ok", "candles": [[int(t(MON, 9, 15).timestamp()), 0, 0, 0, 5, 1]]}
    assert h.price_at(stale, t(MON, 10, 30)) is None          # last trade over 30 min old


@pytest.mark.parametrize("bad", [{}, {"s": "error", "message": "x"}, {"s": "ok", "data": {"optionsChain": []}}])
def test_parse_chain_rejects_bad_responses(bad):
    with pytest.raises(h._Retry):
        h.parse_chain(bad)


# ------------------------------------------------------------------ starting tomorrow
def test_history_starts_tomorrow_with_the_current_series_mid_series(tmp_path):
    w, m = weekly(tmp_path, t(SUN, 20, 0))
    w.tick()
    assert w.records == {} and m.calls == []                  # Sunday: nothing
    run_at(w, t(MON, 10, 29, 59))
    assert w.records == {}
    run_at(w, t(MON, 10, 30, 1))
    rec = w.records["2026-12-01"]
    assert rec["status"] == "open" and rec["day_one"] == "2026-11-25"     # series began Wed 25 Nov
    assert rec["entry"]["mid_series"] is True and rec["entry"]["late"] is False
    assert rec["pe"] == {**rec["pe"], "strike": 25000, "symbol": PE_SYM, "entry": 89.7}
    assert rec["ce"] == {**rec["ce"], "strike": 26000, "symbol": CE_SYM, "entry": 60.25}
    assert "History started on Mon 30 Nov" in rec["notes"][0]


def test_full_cycle_expiry_then_next_series_from_wednesday(tmp_path):
    w, m = weekly(tmp_path, t(MON, 10, 30, 1))
    w.tick()
    m.peaks = (25300, 25800)                                   # OI moves - strikes must not
    run_at(w, t(TUE, 10, 30, 1))
    assert list(w.records) == ["2026-12-01"]                   # expiry day: same series, nothing new
    m.quote = {PE_SYM: 4.1, CE_SYM: 0.35, "NSE:NIFTY50-INDEX": 25480.0}
    run_at(w, t(TUE, 14, 29, 59))
    assert w.records["2026-12-01"]["status"] == "open"
    run_at(w, t(TUE, 14, 30, 1))
    old = w.records["2026-12-01"]
    assert old["status"] == "closed" and (old["pe"]["exit"], old["ce"]["exit"]) == (4.1, 0.35)
    assert old["pe"]["strike"] == 25000 and old["ce"]["strike"] == 26000 and old["exit"]["source"] == "live"

    run_at(w, t(WED, 10, 30, 1))                               # next series starts Wednesday
    new = w.records["2026-12-08"]
    assert new["day_one"] == "2026-12-02" and new["entry"]["mid_series"] is False
    assert new["pe"]["strike"] == 25300 and new["pe"]["symbol"] == sym(D(2026, 12, 8), 25300, "PE")


def test_strikes_stay_fixed_until_expiry(tmp_path):
    w, m = weekly(tmp_path, t(WED, 10, 30, 1))
    w.records["2026-12-01"] = closed_record(TUE, D(2026, 11, 25))
    w.tick()
    m.peaks = (25300, 25800)
    calls = len(m.calls)
    run_at(w, t(THU, 10, 30, 1), t(D(2026, 12, 4), 10, 30, 1), t(D(2026, 12, 7), 10, 30, 1),
           t(D(2026, 12, 8), 10, 30, 1))
    rec = w.records["2026-12-08"]
    assert rec["pe"]["strike"] == 25000 and rec["ce"]["strike"] == 26000
    assert m.calls[calls:].count("optionchain") == 4          # checked daily, never replaced


def test_tuesday_holiday_moves_expiry_to_monday_and_next_series_to_wednesday(tmp_path):
    hol = {D(2026, 12, 8)}
    w, m = weekly(tmp_path, t(WED, 10, 30, 1), holidays=hol)
    w.records["2026-12-01"] = closed_record(TUE, D(2026, 11, 25))
    w.tick()
    rec = w.records["2026-12-07"]
    assert rec["day_one"] == "2026-12-02" and rec["expiry"] == "2026-12-07"
    run_at(w, t(D(2026, 12, 7), 14, 30, 1))
    assert w.records["2026-12-07"]["status"] == "closed"
    calls = len(m.calls)
    run_at(w, t(D(2026, 12, 8), 10, 30, 1), t(D(2026, 12, 8), 11, 0))
    assert m.calls[calls:] == ["history:5"]                   # holiday: one check, nothing else
    run_at(w, t(D(2026, 12, 9), 10, 30, 1))
    nxt = w.records["2026-12-15"]
    assert nxt["day_one"] == "2026-12-09" and nxt["status"] == "open"
    row = next(r for r in w.snapshot()["rows"] if r["expiry"].startswith("Mon 07 Dec"))
    assert row["expiry_shifted"] is True


def test_wednesday_holiday_makes_thursday_day_one(tmp_path):
    w, _ = weekly(tmp_path, t(WED, 10, 30, 1), holidays={WED})
    w.records["2026-12-01"] = closed_record(TUE, D(2026, 11, 25))
    w.tick()
    assert "2026-12-08" not in w.records
    run_at(w, t(THU, 10, 30, 1))
    rec = w.records["2026-12-08"]
    assert rec["day_one"] == "2026-12-03" and rec["status"] == "open" and not rec["entry"]["mid_series"]


# ------------------------------------------------------------------ missed / late
def test_day_one_missed_is_recorded_not_guessed(tmp_path):
    w, m = weekly(tmp_path, t(THU, 10, 30, 1))
    w.records["2026-12-01"] = closed_record(TUE, D(2026, 11, 25))
    w.tick()
    rec = w.records["2026-12-08"]
    assert rec["status"] == "missed" and rec["day_one"] == "2026-12-02" and rec["pe"] is None
    assert "Wed 02 Dec" in rec["notes"][0]


def test_whole_series_missed_keep_a_row_for_every_expiry(tmp_path):
    w, _ = weekly(tmp_path, t(D(2026, 12, 16), 10, 30, 1))   # app off from 02 Dec to 15 Dec
    w.records["2026-12-01"] = closed_record(TUE, D(2026, 11, 25))
    w.tick()
    assert w.records["2026-12-08"]["status"] == "missed" and w.records["2026-12-08"]["day_one"] == "2026-12-02"
    assert w.records["2026-12-15"]["status"] == "missed" and w.records["2026-12-15"]["day_one"] == "2026-12-09"
    assert w.records["2026-12-22"]["status"] == "open" and w.records["2026-12-22"]["day_one"] == "2026-12-16"
    assert [r["expiry"] for r in w.snapshot()["rows"]][:3] == ["Tue 22 Dec 2026", "Tue 15 Dec 2026",
                                                              "Tue 08 Dec 2026"]


def test_late_on_day_one_uses_1030_prices_from_candles(tmp_path):
    w, m = weekly(tmp_path, t(WED, 11, 45))
    w.records["2026-12-01"] = closed_record(TUE, D(2026, 11, 25))
    exp = D(2026, 12, 8)
    m.minute[(sym(exp, 25000, "PE"), WED)] = {"10:29": 91.0, "10:30": 92.0}
    m.minute[(sym(exp, 26000, "CE"), WED)] = {"10:29": 58.5}
    w.tick()
    rec = w.records["2026-12-08"]
    assert rec["entry"]["late"] is True and rec["entry"]["source"] == "1-minute candles"
    assert (rec["pe"]["entry"], rec["ce"]["entry"]) == (91.0, 58.5) and "Captured late" in rec["notes"][0]


def test_late_without_candles_uses_live_price(tmp_path):
    w, _ = weekly(tmp_path, t(WED, 12, 0))
    w.records["2026-12-01"] = closed_record(TUE, D(2026, 11, 25))
    w.tick()
    rec = w.records["2026-12-08"]
    assert rec["pe"]["entry"] == 89.7 and rec["entry"]["source"] == "live"
    assert any("weren't available" in n for n in rec["notes"])


def test_after_close_on_day_one_is_missed(tmp_path):
    w, m = weekly(tmp_path, t(WED, 16, 5))
    w.records["2026-12-01"] = closed_record(TUE, D(2026, 11, 25))
    w.tick()
    assert w.records["2026-12-08"]["status"] == "missed"


def test_fresh_history_after_close_waits_for_next_1030(tmp_path):
    w, _ = weekly(tmp_path, t(MON, 16, 5))
    w.tick()
    assert w.records == {}
    run_at(w, t(TUE, 10, 30, 1))
    rec = w.records["2026-12-01"]
    assert rec["status"] == "open" and rec["entry"]["mid_series"] is True


def test_chain_failure_retries_later(tmp_path):
    w, m = weekly(tmp_path, t(MON, 10, 30))
    m.fail.add("chain")
    w.tick()
    assert w.records == {} and "retrying" in w.status
    run_at(w, t(MON, 10, 31))
    assert m.calls.count("optionchain") == 1                  # waits before retrying
    m.fail.clear()
    run_at(w, t(MON, 10, 32, 30))
    assert w.records["2026-12-01"]["status"] == "open"


def test_login_failure_does_not_crash(tmp_path):
    w, m = weekly(tmp_path, t(MON, 10, 30))

    def no_login(*a, **k):
        raise FyersAuthError("Verify PIN: wrong pin\nmore")

    m.history = no_login
    w.tick()
    assert w.records == {} and w.status.startswith("Waiting for Fyers login: Verify PIN: wrong pin")


# ------------------------------------------------------------------ exit
def open_series(tmp_path):
    w, m = weekly(tmp_path, t(MON, 10, 30, 2))
    w.tick()
    return w, m


def test_missed_1430_is_backfilled_from_candles(tmp_path):
    w, m = open_series(tmp_path)
    m.minute[(PE_SYM, TUE)] = {"14:29": 3.95}
    m.minute[(CE_SYM, TUE)] = {"14:28": 0.5, "14:29": 0.4}
    run_at(w, t(TUE, 15, 40))
    rec = w.records["2026-12-01"]
    assert rec["status"] == "closed" and (rec["pe"]["exit"], rec["ce"]["exit"]) == (3.95, 0.4)
    assert rec["exit"]["late"] is True and rec["exit"]["source"] == "1-minute candles"
    assert "quotes" not in m.calls                            # never uses a post-14:30 live price


def test_live_quote_failure_at_1430_falls_back_to_candles(tmp_path):
    w, m = open_series(tmp_path)
    m.fail.add("quotes")
    m.minute[(PE_SYM, TUE)] = {"14:29": 4.0}
    m.minute[(CE_SYM, TUE)] = {"14:29": 0.3}
    run_at(w, t(TUE, 14, 30, 5))
    rec = w.records["2026-12-01"]
    assert rec["status"] == "closed" and (rec["pe"]["exit"], rec["ce"]["exit"]) == (4.0, 0.3)


def test_exit_not_available_retries_then_gives_up(tmp_path):
    w, m = open_series(tmp_path)
    m.fail.add("chain")                                        # isolate the exit path
    w._decided = WED.isoformat()
    run_at(w, t(WED, 9, 0))
    assert w.records["2026-12-01"]["status"] == "open" and "retrying" in w.status
    w._retry_at = None
    w._decided = D(2026, 12, 7).isoformat()
    run_at(w, t(D(2026, 12, 7), 9, 0))
    rec = w.records["2026-12-01"]
    assert rec["status"] == "exit_missed" and "couldn't be loaded" in rec["notes"][-1]


def test_records_survive_restart(tmp_path):
    w, _ = open_series(tmp_path)
    w2, m2 = weekly(tmp_path, t(TUE, 14, 30, 1))
    assert w2.records["2026-12-01"]["pe"]["strike"] == 25000
    w2.tick()
    assert w2.records["2026-12-01"]["status"] == "closed"
    assert h.NiftyWeekly(m2, tmp_path).records["2026-12-01"]["status"] == "closed"


def test_corrupt_or_old_file_starts_empty(tmp_path):
    (tmp_path / "history").mkdir()
    f = tmp_path / "history" / "nifty_weekly.json"
    f.write_text("{not json", encoding="utf-8")
    assert h.NiftyWeekly(FakeService(), tmp_path).records == {}
    f.write_text('{"version": 1, "records": {"2026-11-30": {}}}', encoding="utf-8")
    assert h.NiftyWeekly(FakeService(), tmp_path).records == {}


# ------------------------------------------------------------------ schedule
def test_next_event_and_sleep(tmp_path):
    w, _ = weekly(tmp_path, t(SUN, 18, 0))
    label, when = w.next_event(w._now())
    assert label.startswith("10:30") and when == t(MON, 10, 30)
    assert w._sleep_for(t(MON, 10, 29, 50)) == 10.0           # wakes exactly at 10:30
    assert w._sleep_for(t(MON, 12, 0)) == 30.0
    run_at(w, t(MON, 10, 30, 1))
    label, when = w.next_event(w._now())
    assert label.startswith("14:30") and when == t(TUE, 14, 30)
    run_at(w, t(TUE, 14, 30, 1))
    label, when = w.next_event(w._now())
    assert label.startswith("10:30") and when == t(WED, 10, 30)


def test_snapshot_computes_changes(tmp_path):
    w, m = open_series(tmp_path)
    m.quote = {PE_SYM: 4.1, CE_SYM: 0.35}
    run_at(w, t(TUE, 14, 30, 1))
    row = w.snapshot()["rows"][0]
    assert row["pe"]["change"] == pytest.approx(4.1 - 89.7) and row["ce"]["change"] == pytest.approx(0.35 - 60.25)
    assert row["total_entry"] == pytest.approx(149.95) and row["total_exit"] == pytest.approx(4.45)
    assert row["total_change_pct"] == pytest.approx((4.45 - 149.95) / 149.95 * 100)
    assert row["expiry_shifted"] is False and row["mid_series"] is True


# ------------------------------------------------------------------ page
def page(tmp_path, w, svc=None):
    return client(svc or FakeService(), tmp_path, weekly=w)


def test_history_tab_redirects_to_nifty_weekly(tmp_path):
    w, _ = weekly(tmp_path, t(MON, 9, 0))
    c = page(tmp_path, w)
    r = c.get("/history")
    assert r.status_code == 302 and r.headers["Location"].endswith("/history/nifty-weekly")
    html = c.get("/history/nifty-weekly").get_data(as_text=True)
    assert ">History</a>" in html and "Nifty Weekly" in html and "Nothing captured yet" in html


def test_page_renders_every_status(tmp_path):
    w, m = open_series(tmp_path)
    w.records["2026-11-24"] = h.NiftyWeekly._base(D(2026, 11, 24), D(2026, 11, 18), "missed", "app off")
    shifted = {**closed_record(D(2026, 11, 16), D(2026, 11, 11)),
               "exit": {"at": "2026-11-16T15:40:00+05:30", "late": True, "source": "1-minute candles"}}
    w.records["2026-11-16"] = shifted
    w.records["2026-11-10"] = {**closed_record(D(2026, 11, 10), D(2026, 11, 4)), "status": "exit_missed"}

    svc = FakeService()
    svc.payloads["quotes"] = {"s": "ok", "d": [{"n": PE_SYM, "s": "ok", "v": {"lp": 70.0}},
                                              {"n": CE_SYM, "s": "ok", "v": {"lp": 45.0}}]}
    r = page(tmp_path, w, svc).get("/history/nifty-weekly")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "25,000" in html and "26,000" in html and "₹89.70" in html and "₹60.25" in html
    assert "now ₹70.00" in html and "now ₹45.00" in html     # live price of the current contracts
    for label in ("Current series", "Waiting for expiry", "Closed", "Missed", "Exit missing", "backfilled",
                  "mid-series", ">holiday<"):
        assert label in html
    assert "-₹78.00" in html                                  # PE change 2.00 - 80.00


def test_api_json(tmp_path):
    w, _ = open_series(tmp_path)
    data = page(tmp_path, w).get("/api/history/nifty-weekly").get_json()
    assert data["open"]["pe"]["strike"] == 25000 and data["rows"][0]["status"] == "open"
    assert data["open"]["day_one"] == "Wed 25 Nov 2026" and "live" in data


def test_page_survives_quote_errors(tmp_path):
    w, _ = open_series(tmp_path)
    svc = FakeService()

    def broken(symbols, max_age):
        raise FyersAuthError("login failed")

    svc.cached_quotes = broken
    r = page(tmp_path, w, svc).get("/history/nifty-weekly")
    assert r.status_code == 200 and "login failed" in r.get_data(as_text=True)
