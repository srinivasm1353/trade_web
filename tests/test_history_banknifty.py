"""History -> Bank Nifty Expiry: monthly series (last Tuesday of the month, or the trading day before).

Real 2026-27 calendar: Tue 24 Nov (Guru Nanak Jayanti) and Tue 26 Jan (Republic Day) are holidays, so
November's expiry is Mon 23 Nov and January's is Mon 25 Jan.
  series: expiry Mon 23 Nov -> day one Wed 25 Nov -> expiry Tue 29 Dec -> day one Wed 30 Dec
          -> expiry Mon 25 Jan -> day one Wed 27 Jan -> expiry Tue 23 Feb ...
History starts "tomorrow", Wed 02 Dec 2026.
"""

from datetime import date, timedelta

import pytest

from app import history as h

from .test_app import FakeService, client
from .test_history import Clock, FakeMarket, run_at, sym, t, weekdays

D = date
HOLIDAYS = {D(2026, 11, 24), D(2027, 1, 26)}
TOMORROW = D(2026, 12, 2)
DEC_EXP, JAN_EXP = D(2026, 12, 29), D(2027, 1, 25)
PE_SYM, CE_SYM = (sym(DEC_EXP, 25000, "PE", "BANKNIFTY"), sym(DEC_EXP, 26000, "CE", "BANKNIFTY"))


def monthly(tmp_path, now, holidays=HOLIDAYS):
    clock = Clock(now)
    market = FakeMarket(clock, holidays, product=h.BANKNIFTY_MONTHLY, prefix="BANKNIFTY")
    return h.BankNiftyMonthly(market, tmp_path, now=clock), market


def closed(expiry: date, day_one: date) -> dict:
    rec = h.ExpiryHistory._base(expiry, day_one, "closed")
    rec.update({"entry": {"at": t(day_one, 10, 30).isoformat(), "late": False, "source": "live"},
                "exit": {"at": t(expiry, 14, 30).isoformat(), "late": False, "source": "live"},
                "pe": {"symbol": "NSE:BN-PE", "strike": 60000, "entry": 400.0, "exit": 5.0},
                "ce": {"symbol": "NSE:BN-CE", "strike": 62000, "entry": 350.0, "exit": 2.0}})
    return rec


# ------------------------------------------------------------------ monthly calendar
def test_last_tuesday_and_monthly_shift():
    assert h.last_tuesday(2026, 12) == DEC_EXP and h.last_tuesday(2026, 11) == D(2026, 11, 24)
    assert h.last_tuesday(2027, 1) == D(2027, 1, 26) and h.last_tuesday(2027, 2) == D(2027, 2, 23)
    m = h.MONTHLY
    assert m.shift(DEC_EXP, 1) == D(2027, 1, 26) and m.shift(D(2027, 1, 26), -1) == DEC_EXP   # across years
    assert m.shift(DEC_EXP, -13) == h.last_tuesday(2025, 11)
    assert m.anchor_of(JAN_EXP) == D(2027, 1, 26)            # holiday-shifted Monday belongs to that month


def test_monthly_expiry_and_day_one_follow_holidays():
    cal = weekdays(holidays=HOLIDAYS)
    m = h.MONTHLY
    assert m.expiry(D(2026, 11, 24), cal) == D(2026, 11, 23)  # Tue holiday -> Monday
    assert m.expiry(D(2026, 12, 29), cal) == DEC_EXP
    assert m.expiry(D(2027, 1, 26), cal) == JAN_EXP
    assert m.day_one(DEC_EXP, cal) == D(2026, 11, 25)         # Tue 24 Nov holiday -> Wednesday
    assert m.day_one(JAN_EXP, cal) == D(2026, 12, 30)
    assert m.day_one(D(2027, 2, 23), cal) == D(2027, 1, 27)   # after Mon 25 Jan expiry, Tue 26 holiday


# ------------------------------------------------------------------ starting tomorrow
def test_history_starts_tomorrow_mid_series(tmp_path):
    w, m = monthly(tmp_path, t(D(2026, 12, 1), 22, 15))      # tonight: market closed
    w.tick()
    assert w.records == {}
    run_at(w, t(TOMORROW, 10, 29, 59))
    assert w.records == {}
    run_at(w, t(TOMORROW, 10, 30, 1))
    rec = w.records["2026-12-29"]
    assert rec["status"] == "open" and rec["day_one"] == "2026-11-25" and rec["entry"]["mid_series"] is True
    assert (rec["pe"]["symbol"], rec["pe"]["strike"], rec["pe"]["entry"]) == (PE_SYM, 25000, 89.7)
    assert (rec["ce"]["symbol"], rec["ce"]["strike"], rec["ce"]["entry"]) == (CE_SYM, 26000, 60.25)
    assert "History started on Wed 02 Dec" in rec["notes"][0]


def test_full_month_cycle_then_next_series(tmp_path):
    w, m = monthly(tmp_path, t(TOMORROW, 10, 30, 1))
    w.tick()
    m.peaks = (25300, 25800)                                   # OI moves during the month
    d = TOMORROW + timedelta(days=1)
    while d < DEC_EXP:                                          # every trading day until expiry
        run_at(w, t(d, 10, 30, 1))
        d += timedelta(days=1)
    rec = w.records["2026-12-29"]
    assert list(w.records) == ["2026-12-29"] and rec["pe"]["strike"] == 25000 and rec["ce"]["strike"] == 26000

    m.quote = {PE_SYM: 3.5, CE_SYM: 1.25, h.BANKNIFTY: 61000.0}
    run_at(w, t(DEC_EXP, 10, 30, 1), t(DEC_EXP, 14, 30, 1))
    rec = w.records["2026-12-29"]
    assert rec["status"] == "closed" and (rec["pe"]["exit"], rec["ce"]["exit"]) == (3.5, 1.25)
    assert rec["exit"]["spot"] == 61000.0 and rec["exit"]["source"] == "live"

    run_at(w, t(D(2026, 12, 30), 10, 30, 1))                   # next series starts the day after
    jan = w.records["2027-01-25"]
    assert jan["day_one"] == "2026-12-30" and jan["entry"]["mid_series"] is False
    assert jan["pe"]["strike"] == 25300 and jan["pe"]["symbol"] == sym(JAN_EXP, 25300, "PE", "BANKNIFTY")
    row = next(r for r in w.snapshot()["rows"] if r["expiry"].startswith("Mon 25 Jan"))
    assert row["expiry_shifted"] is True                       # Republic Day moved it to Monday

    run_at(w, t(JAN_EXP, 14, 30, 1), t(D(2027, 1, 26), 10, 30, 1), t(D(2027, 1, 27), 10, 30, 1))
    assert w.records["2027-01-25"]["status"] == "closed"
    assert w.records["2027-02-23"]["day_one"] == "2027-01-27"  # Tue 26 Jan holiday: starts Wednesday


def test_day_one_missed_is_recorded(tmp_path):
    w, m = monthly(tmp_path, t(D(2026, 12, 31), 10, 30, 1))
    w.records["2026-12-29"] = closed(DEC_EXP, D(2026, 11, 25))
    w.tick()
    rec = w.records["2027-01-25"]
    assert rec["status"] == "missed" and rec["day_one"] == "2026-12-30" and rec["pe"] is None


def test_whole_months_missed_keep_a_row_each(tmp_path):
    w, _ = monthly(tmp_path, t(D(2027, 1, 27), 10, 30, 1))  # off from 30 Dec until Feb series' day one
    w.records["2026-11-23"] = closed(D(2026, 11, 23), D(2026, 10, 28))
    w.tick()
    assert w.records["2026-12-29"]["status"] == "missed" and w.records["2026-12-29"]["day_one"] == "2026-11-25"
    assert w.records["2027-01-25"]["status"] == "missed" and w.records["2027-01-25"]["day_one"] == "2026-12-30"
    assert w.records["2027-02-23"]["status"] == "open" and w.records["2027-02-23"]["day_one"] == "2027-01-27"


def test_missed_1430_on_expiry_is_backfilled(tmp_path):
    w, m = monthly(tmp_path, t(TOMORROW, 10, 30, 1))
    w.tick()
    m.minute[(PE_SYM, DEC_EXP)] = {"14:29": 2.95}
    m.minute[(CE_SYM, DEC_EXP)] = {"14:29": 0.8}
    run_at(w, t(DEC_EXP, 15, 10))
    rec = w.records["2026-12-29"]
    assert rec["status"] == "closed" and (rec["pe"]["exit"], rec["ce"]["exit"]) == (2.95, 0.8)
    assert rec["exit"]["late"] is True


def test_next_event_points_at_month_end(tmp_path):
    w, _ = monthly(tmp_path, t(TOMORROW, 10, 30, 1))
    w.tick()
    label, when = w.next_event(t(D(2026, 12, 10), 12, 0))
    assert label.startswith("14:30") and when == t(DEC_EXP, 14, 30)


def test_products_keep_separate_files(tmp_path):
    w, _ = monthly(tmp_path, t(TOMORROW, 10, 30, 1))
    w.tick()
    assert (tmp_path / "history" / "banknifty_monthly.json").exists()
    assert not (tmp_path / "history" / "nifty_weekly.json").exists()
    assert h.NiftyWeekly(FakeService(), tmp_path).records == {}
    assert list(h.BankNiftyMonthly(FakeService(), tmp_path).records) == ["2026-12-29"]


# ------------------------------------------------------------------ page
def test_bank_nifty_tab_renders(tmp_path):
    w, _ = monthly(tmp_path, t(TOMORROW, 10, 30, 1))
    w.tick()
    svc = FakeService()
    svc.payloads["quotes"] = {"s": "ok", "d": [{"n": PE_SYM, "s": "ok", "v": {"lp": 70.0}},
                                              {"n": CE_SYM, "s": "ok", "v": {"lp": 45.0}}]}
    c = client(svc, tmp_path, monthly=w)
    html = c.get("/history/banknifty-monthly").get_data(as_text=True)
    assert "Bank Nifty Expiry" in html and "Nifty Weekly" in html            # both sub-tabs
    assert 'href="/history/banknifty-monthly" class="active"' in html
    assert "BANK NIFTY monthly expiry" in html and "last Tuesday of the month" in html
    assert "Tue 29 Dec 2026" in html and "Wed 25 Nov 2026" in html and "mid-series" in html
    assert "now ₹70.00" in html and "banknifty_monthly.json" in html
    nifty = c.get("/history/nifty-weekly").get_data(as_text=True)
    assert 'href="/history/nifty-weekly" class="active"' in nifty and "every <strong>Tuesday" in nifty


def test_api_and_unknown_tab(tmp_path):
    w, _ = monthly(tmp_path, t(TOMORROW, 10, 30, 1))
    w.tick()
    c = client(FakeService(), tmp_path, monthly=w)
    data = c.get("/api/history/banknifty-monthly").get_json()
    assert data["open"]["expiry"] == "Tue 29 Dec 2026" and data["open"]["pe"]["strike"] == 25000
    assert c.get("/history/nope").status_code == 404
    assert c.get("/api/history/nope").status_code == 404


@pytest.mark.parametrize("key", ["nifty-weekly", "banknifty-monthly"])
def test_empty_tabs_render(tmp_path, key):
    r = client(FakeService(), tmp_path).get(f"/history/{key}")
    assert r.status_code == 200 and "Nothing captured yet" in r.get_data(as_text=True)
