import copy
import tempfile
from pathlib import Path

import pytest

from app import __version__, _inr, _qty, create_app
from app import viewmodels as vm
from app.config import CredentialsError, parse_credentials
from app.fyers_service import FyersAuthError
from app.history import BankNiftyMonthly, NiftyWeekly
from app.index_trade import IndexTrader
from app.notify import Telegram

GOOD = """
# my fyers keys
FY_ID: xa12345
App ID = abcd1234ef-100
secret_key = "S3CR3T"
redirect_uri = https://trade.fyers.in/api-login/redirect-uri/index.html
TOTP Key = abcd efgh ijkl mnop
PIN = 1234
"""


def test_parse_credentials_flexible_keys():
    c = parse_credentials(GOOD)
    assert c.fy_id == "XA12345"
    assert c.app_id == "ABCD1234EF-100"
    assert c.app_id_short == "ABCD1234EF" and c.app_type == "100"
    assert c.secret_key == "S3CR3T"
    assert c.totp_key == "ABCDEFGHIJKLMNOP"
    assert c.pin == "1234"


def test_missing_fields_reported():
    with pytest.raises(CredentialsError, match="pin"):
        parse_credentials(GOOD.replace("PIN = 1234", ""))


def test_formatters():
    assert _inr(1234567.5) == "₹12,34,567.50"
    assert _inr(-950) == "-₹950.00"
    assert _inr(950, signed=True) == "+₹950.00"
    assert _inr(None) == "-" and _inr("abc") == "-"
    assert _qty(100.0) == "100" and _qty(None) == "-"


# ---------------------------------------------------------------- payloads
# Shaped like real Fyers API v3 responses.
REAL = {
    "profile": {"s": "ok", "code": 200, "message": "", "data": {
        "fy_id": "XA12345", "name": "SRINIVAS", "display_name": None, "email_id": "s@example.com",
        "PAN": "ABCDE1234F", "mobile_number": "9876543210", "totp": True,
        "ddpi_enabled": False, "mtf_enabled": False, "pin_change_date": "", "pwd_change_date": None}},
    "funds": {"s": "ok", "code": 200, "message": "", "fund_limit": [
        {"id": 1, "title": "Total Balance", "equityAmount": 250000.0, "commodityAmount": 0},
        {"id": 2, "title": "Utilized Amount", "equityAmount": 69499.75, "commodityAmount": 0},
        {"id": 3, "title": "Clear Balance", "equityAmount": 250000.0, "commodityAmount": 0},
        {"id": 4, "title": "Realized Profit and Loss", "equityAmount": -320.0, "commodityAmount": 0},
        {"id": 10, "title": "Available Balance", "equityAmount": 180500.25, "commodityAmount": 0}]},
    # Real holdings "overall" uses total_pl - NOT total_pnl (the original crash).
    "holdings": {"s": "ok", "code": 200, "message": "",
                 "overall": {"count_total": 1, "pnl_perc": 4.34, "total_current_value": 36520.5,
                             "total_investment": 35000.0, "total_pl": 1520.5},
                 "holdings": [{"symbol": "NSE:TCS-EQ", "quantity": 10, "costPrice": 3500, "ltp": 3652.05,
                               "marketVal": 36520.5, "pl": 1520.5, "holdingType": "T1"}]},
    "positions": {"s": "ok", "code": 200, "message": "",
                  "overall": {"count_open": 1, "count_total": 1, "pl_realized": 0,
                              "pl_total": -320.0, "pl_unrealized": -320.0},
                  "netPositions": [{"symbol": "NSE:SBIN-EQ", "productType": "INTRADAY", "netQty": 100,
                                    "netAvg": 812.4, "ltp": 809.2, "pl": -320.0,
                                    "realized_profit": 0, "unrealized_profit": -320.0}]},
}


REAL["quotes"] = {"s": "ok", "code": 200, "d": [
    {"n": "NSE:NIFTY50-INDEX", "s": "ok", "v": {
        "ch": 152.35, "chp": 0.63, "lp": 24310.5, "open_price": 24180.0, "high_price": 24342.1,
        "low_price": 24150.25, "prev_close_price": 24158.15, "short_name": "NIFTY50-INDEX"}},
    {"n": "NSE:NIFTYBANK-INDEX", "s": "ok", "v": {
        "ch": -210.4, "chp": -0.4, "lp": 52390.75, "open_price": 52610.0, "high_price": 52700.0,
        "low_price": 52301.2, "prev_close_price": 52601.15, "short_name": "NIFTYBANK-INDEX"}}]}


def _chain(spot, step, pe_peak, ce_peak, n=10):
    rows = [{"strike_price": -1, "option_type": "", "symbol": "NSE:NIFTY50-INDEX", "ltp": spot}]
    atm = round(spot / step) * step
    for k in range(-n, n + 1):
        strike = atm + k * step
        pe_oi = 9_00_000 + (8_000_000 if strike == pe_peak else 0) + abs(k) * 10_000
        ce_oi = 8_00_000 + (6_500_000 if strike == ce_peak else 0) + abs(k) * 10_000
        pe_ch = 1_250_000 if strike == pe_peak else 0
        ce_ch = -300_000 if strike == ce_peak else 0
        rows.append({"strike_price": strike, "option_type": "PE", "oi": pe_oi, "oich": pe_ch,
                     "oichp": 18.2, "ltp": 50.5, "prev_oi": pe_oi})
        rows.append({"strike_price": strike, "option_type": "CE", "oi": ce_oi, "oich": ce_ch,
                     "oichp": -4.4, "ltp": 40.1, "prev_oi": ce_oi})
    return {"s": "ok", "code": 200, "message": "", "data": {
        "callOi": 1.2e8, "putOi": 1.08e8, "optionsChain": rows,
        "expiryData": [{"date": "02-12-2026", "expiry": "1764669600"}, {"date": "09-12-2026", "expiry": "1765274400"}],
        "indiavixData": {"ltp": 12.3}}}


REAL["optionchain"] = {
    "NSE:NIFTY50-INDEX": _chain(24310.5, 50, pe_peak=24000, ce_peak=24500),
    "NSE:NIFTYBANK-INDEX": _chain(52390.75, 100, pe_peak=52000, ce_peak=53000),
}


class FakeService:
    def __init__(self, payloads=None, raise_on=None):
        self.payloads = copy.deepcopy(payloads if payloads is not None else REAL)
        self.raise_on = raise_on or {}
        self.cleared = False

    def _get(self, name):
        if name in self.raise_on:
            raise self.raise_on[name]
        return self.payloads.get(name)

    def profile(self): return self._get("profile")
    def funds(self): return self._get("funds")
    def holdings(self): return self._get("holdings")
    def positions(self): return self._get("positions")
    def quotes(self, symbols, wait=0): return self._get("quotes")
    def cached_quotes(self, symbols, max_age): return self._get("quotes")

    def cached_optionchain(self, symbol, max_age):
        chains = self._get("optionchain")
        return chains.get(symbol) if isinstance(chains, dict) and "s" not in chains else chains
    def api_usage(self): return {"data": {"used_today": 123, "daily_limit": 4500, "paused": False}}
    def token_created_at(self): return "26 Nov 2026, 09:00 AM"
    def is_connected(self): return True
    def clear_token(self): self.cleared = True


class FakeScanner:
    def __init__(self, snap=None):
        self.snap = snap or {"session": "26 Nov 2026", "live": True, "status": "Live", "last_scan": "10:35:08 AM",
                             "window": "10:30–10:35",
                             "H5": [{"symbol": "UP", "sector": "IT", "industry": "Information Technology",
                                     "close": 1012.0, "level": 1010.0, "dist_pct": 0.2, "candle": "10:30",
                                     "past10": False, "earlier_crossings": 0}],
                             "L5": [], "notes": []}

    def snapshot(self):
        return dict(self.snap)


class FakeSwing:
    def __init__(self, snap=None, can_run=True):
        self.can_run = can_run
        self.snap = snap or {
            "session": "26 Nov 2026", "month": "Nov 2026", "generated_at": "26 Nov 04:00 PM",
            "rows": [{"symbol": "M&M", "name": "Mahindra & Mahindra Ltd.", "sector": "Auto",
                      "industry": "Automobile and Auto Components", "close": 3052.5, "chg_pct": 1.2,
                      "month_open": 2900.0, "zone": "Month-H5", "level": 3040.0, "dist_pct": 0.41,
                      "side": "above"},
                     {"symbol": "SBIN", "name": "State Bank of India", "sector": "Financials",
                      "industry": "Financial Services", "close": 801.0, "chg_pct": -0.6,
                      "month_open": 830.0, "zone": "Month-L5", "level": 803.0, "dist_pct": -0.25,
                      "side": "below"}],
            "notes": ["3 stocks have no monthly levels"], "universe": "500 stocks · NSE list",
            "status": "Done", "running": False, "progress": None, "next_run": "Fri 27 Nov 04:00 PM",
            "market_hours": False}

    def snapshot(self):
        return dict(self.snap)

    def request_run(self):
        return self.can_run


def client(svc=None, tmp_path=None, scanner=None, swing=None, weekly=None, monthly=None, trader=None,
           telegram=None):
    svc = svc or FakeService()
    data_dir = Path(tmp_path) if tmp_path else Path(tempfile.mkdtemp())
    app = create_app(svc, strict_templates=True, log_dir=tmp_path,
                     scanner=scanner or FakeScanner(), swing=swing or FakeSwing(),
                     nifty_weekly=weekly or NiftyWeekly(svc, data_dir),
                     banknifty_monthly=monthly or BankNiftyMonthly(svc, data_dir),
                     index_trader=trader or IndexTrader(svc, data_dir),
                     telegram=telegram or Telegram(data_dir, start=False))
    return app.test_client()


def test_dashboard_renders_real_shapes(tmp_path):
    r = client(tmp_path=tmp_path).get("/")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "SRINIVAS" in html and "₹2,50,000.00" in html and "₹1,80,500.25" in html
    assert "NSE:SBIN-EQ" in html and "NSE:TCS-EQ" in html
    assert "+₹1,520.50" in html  # holdings total from total_pl
    assert "ABCDE1234F" not in html and "9876543210" not in html  # masked


def test_original_crash_total_pnl_missing(tmp_path):
    """The exact bug reported: holdings overall without total_pnl."""
    p = copy.deepcopy(REAL)
    p["holdings"]["overall"] = {"count_total": 1, "total_pl": 1520.5}
    r = client(FakeService(p), tmp_path).get("/")
    assert r.status_code == 200 and "+₹1,520.50" in r.get_data(as_text=True)


BROKEN = {
    "empty_dicts": {"profile": {}, "funds": {}, "holdings": {}, "positions": {}},
    "nones": {"profile": None, "funds": None, "holdings": None, "positions": None},
    "no_overall": {**REAL, "holdings": {"s": "ok", "holdings": REAL["holdings"]["holdings"]},
                   "positions": {"s": "ok", "netPositions": REAL["positions"]["netPositions"]}},
    "string_numbers": {**REAL, "holdings": {"s": "ok", "overall": {"total_pl": "1,520.50"},
                       "holdings": [{"symbol": "X", "quantity": "10", "costPrice": "3500", "ltp": "abc"}]}},
    "null_fields": {**REAL, "positions": {"s": "ok", "overall": None, "netPositions": [
        {"symbol": None, "netQty": None, "netAvg": None, "ltp": None, "pl": None}]}},
    "garbage_rows": {**REAL, "funds": {"s": "ok", "fund_limit": ["junk", None, {"title": None}]},
                     "holdings": {"s": "ok", "holdings": "not a list"}},
    "api_errors": {"profile": {"s": "error", "code": -99, "message": "Request limit reached"},
                   "funds": {"s": "error", "message": "Server down"},
                   "holdings": {"s": "error"}, "positions": "not even a dict"},
    "empty_account": {**REAL, "holdings": {"s": "ok", "overall": {}, "holdings": []},
                      "positions": {"s": "ok", "overall": {}, "netPositions": []}},
}


@pytest.mark.parametrize("case", BROKEN)
def test_dashboard_never_crashes(case, tmp_path):
    r = client(FakeService(BROKEN[case]), tmp_path).get("/")
    assert r.status_code == 200, r.get_data(as_text=True)[:500]


def test_section_errors_shown_inline(tmp_path):
    html = client(FakeService(BROKEN["api_errors"]), tmp_path).get("/").get_data(as_text=True)
    assert "Request limit reached (code -99)" in html and "Server down" in html


def test_holdings_totals_computed_when_overall_missing():
    h = vm.build_holdings({"s": "ok", "holdings": [
        {"symbol": "A", "quantity": 10, "costPrice": 100, "ltp": 110},
        {"symbol": "B", "quantity": 5, "costPrice": 200, "ltp": 190, "pl": -50}]})
    assert h["invested"] == 2000 and h["current"] == 2050 and h["pl"] == 50
    assert h["rows"][0]["pl"] == 100 and round(h["pl_pct"], 2) == 2.5


def test_login_failure_shows_error_page(tmp_path):
    svc = FakeService(raise_on={"profile": FyersAuthError("Verify PIN: wrong pin")})
    r = client(svc, tmp_path).get("/")
    assert r.status_code == 502 and "wrong pin" in r.get_data(as_text=True)


def test_unexpected_exception_gets_friendly_page_and_log(tmp_path):
    svc = FakeService(raise_on={"funds": RuntimeError("boom")})
    r = client(svc, tmp_path).get("/")
    assert r.status_code == 500 and "Reference" in r.get_data(as_text=True)
    assert "boom" in (tmp_path / "app.log").read_text(encoding="utf-8")


def test_security(tmp_path):
    c = client(tmp_path=tmp_path)
    r = c.get("/")
    assert r.headers["X-Frame-Options"] == "DENY" and r.headers["Cache-Control"] == "no-store"
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]
    assert c.get("/", headers={"Host": "evil.example.com"}).status_code == 400
    assert c.post("/reconnect", headers={"Origin": "https://evil.example.com"}).status_code == 403
    assert c.post("/reconnect", headers={"Origin": "http://localhost"}).status_code == 303
    assert r.headers["Referrer-Policy"] == "same-origin"


def test_public_host_only_when_configured(tmp_path, monkeypatch):
    """On the VPS the proxy forwards Host: srinivasmunigala.in; locally that name is refused."""
    site = {"Host": "srinivasmunigala.in"}
    monkeypatch.delenv("TRADE_WEB_ALLOWED_HOSTS", raising=False)
    assert client(tmp_path=tmp_path).get("/health", headers=site).status_code == 400

    monkeypatch.setenv("TRADE_WEB_ALLOWED_HOSTS", " srinivasmunigala.in , WWW.srinivasmunigala.in ")
    c = client(tmp_path=tmp_path)
    for host in ("srinivasmunigala.in", "www.srinivasmunigala.in", "SrinivasMunigala.in", "127.0.0.1:5000"):
        assert c.get("/health", headers={"Host": host}).status_code == 200, host
    assert c.get("/health", headers={"Host": "evil.example.com"}).status_code == 400
    # the app's own forms on the public site work; other sites still can't post
    own = {**site, "Origin": "https://srinivasmunigala.in", "Sec-Fetch-Site": "same-origin"}
    assert c.post("/reconnect", headers=own).status_code == 303
    assert c.post("/reconnect", headers={**site, "Origin": "https://srinivasmunigala.in"}).status_code == 303
    assert c.post("/reconnect", headers={**site, "Origin": "https://evil.example",
                                         "Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.post("/reconnect", headers={**site, "Origin": "https://evil.example"}).status_code == 403


# The headers real browsers send when a button on the app's own page posts a form. Under
# "Referrer-Policy: no-referrer" Chrome/Edge send "Origin: null" - that used to be refused (403).
BROWSER_OWN_PAGE = [
    {"Origin": "null", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "navigate"},
    {"Origin": "http://127.0.0.1:5000", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "navigate"},
    {"Sec-Fetch-Site": "same-origin"},                                   # Firefox may omit Origin
    {"Origin": "http://127.0.0.1:5000"},                                 # older browser, no Sec-Fetch-*
    {},                                                                  # script on this computer
]
BROWSER_OTHER_SITE = [
    {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    {"Origin": "null", "Sec-Fetch-Site": "cross-site"},                  # sandboxed iframe elsewhere
    {"Origin": "http://127.0.0.1:5000", "Sec-Fetch-Site": "same-site"},  # another port on this machine
    {"Sec-Fetch-Site": "none"},
    {"Origin": "null"},                                                  # old browser, opaque origin
    {"Referer": "https://evil.example/page"},
]
FORM_POSTS = ["/reconnect", "/api/swing/run", "/telegram/test"]


@pytest.mark.parametrize("headers", BROWSER_OWN_PAGE)
@pytest.mark.parametrize("path", FORM_POSTS)
def test_buttons_work_from_the_apps_own_pages(tmp_path, path, headers):
    r = client(tmp_path=tmp_path).post(path, headers=headers, base_url="http://127.0.0.1:5000")
    assert r.status_code == 303, r.get_data(as_text=True)


@pytest.mark.parametrize("headers", BROWSER_OTHER_SITE)
@pytest.mark.parametrize("path", FORM_POSTS)
def test_buttons_refuse_other_sites(tmp_path, path, headers):
    r = client(tmp_path=tmp_path).post(path, headers=headers, base_url="http://127.0.0.1:5000")
    assert r.status_code == 403


def test_api_and_health(tmp_path):
    c = client(tmp_path=tmp_path)
    assert c.get("/api/funds").get_json()["s"] == "ok"
    r = c.get("/api/nope")
    assert r.status_code == 404 and r.get_json()["s"] == "error"
    health = c.get("/health").get_json()
    assert health["status"] == "ok" and health["version"] == __version__
    assert c.get("/missing-page").status_code == 404


# ---------------------------------------------------------------- intraday
def test_intraday_tab_renders(tmp_path):
    c = client(tmp_path=tmp_path)
    html = c.get("/intraday").get_data(as_text=True)
    assert "NIFTY 50" in html and "BANK NIFTY" in html
    assert "24,310.50" in html and "+0.63%" in html and "+152.35" in html
    assert "52,390.75" in html and "-0.40%" in html and "-210.40" in html
    assert 'href="/intraday" class="active"' in html  # tab highlighted
    assert "js/intraday.js" in html
    assert 'href="/intraday"' in c.get("/").get_data(as_text=True)  # tab on every page


def test_intraday_api_json(tmp_path):
    data = client(tmp_path=tmp_path).get("/api/intraday/indices").get_json()
    assert data["s"] == "ok"
    nifty, bank = data["rows"]
    assert nifty["key"] == "nifty" and nifty["price"] == "24,310.50" and nifty["tone"] == "up"
    assert bank["change_pct"] == "-0.40%" and bank["tone"] == "down"


def test_change_computed_when_fyers_omits_it():
    q = vm.build_index_quotes({"s": "ok", "d": [
        {"n": "NSE:NIFTY50-INDEX", "s": "ok", "v": {"lp": 24310.5, "prev_close_price": 24000}}]})
    nifty, bank = q["rows"]
    assert round(nifty["change"], 2) == 310.5 and round(nifty["change_pct"], 2) == 1.29
    assert bank["price"] is None and bank["error"] == "Quote unavailable"


BROKEN_QUOTES = {
    "error": {"s": "error", "code": -99, "message": "Request limit reached"},
    "none": None,
    "empty": {"s": "ok", "d": []},
    "symbol_error": {"s": "ok", "d": [{"n": "NSE:NIFTY50-INDEX", "s": "error",
                                       "v": {"errmsg": "Invalid symbol"}}]},
    "junk": {"s": "ok", "d": ["x", None, {"n": "NSE:NIFTYBANK-INDEX", "v": "bad"}]},
}


@pytest.mark.parametrize("case", BROKEN_QUOTES)
def test_intraday_never_crashes(case, tmp_path):
    svc = FakeService({**REAL, "quotes": BROKEN_QUOTES[case]})
    c = client(svc, tmp_path)
    assert c.get("/intraday").status_code == 200
    assert c.get("/api/intraday/indices").status_code == 200


def test_intraday_login_failure(tmp_path):
    svc = FakeService(raise_on={"quotes": FyersAuthError("Verify TOTP: invalid")})
    c = client(svc, tmp_path)
    assert c.get("/intraday").status_code == 502
    assert c.get("/api/intraday/indices").get_json()["s"] == "error"


def test_intraday_has_h5_and_l5_sections(tmp_path):
    html = client(tmp_path=tmp_path).get("/intraday").get_data(as_text=True)
    assert "Day H5" in html and "Day L5" in html
    assert 'data-side="H5"' in html and 'data-side="L5"' in html
    assert "js/scanner.js" in html and 'data-endpoint="/api/intraday/scan"' in html


def test_scan_api_returns_lists_and_usage(tmp_path):
    data = client(tmp_path=tmp_path).get("/api/intraday/scan").get_json()
    assert data["H5"][0]["symbol"] == "UP" and data["H5"][0]["sector"] == "IT" and data["L5"] == []
    assert data["window"] == "10:30–10:35"
    assert data["usage"]["used_today"] == 123


# ---------------------------------------------------------------- option writers
def test_oi_writers_shown_under_index_spot(tmp_path):
    html = client(tmp_path=tmp_path).get("/intraday").get_data(as_text=True)
    assert "Highest PE writers" in html and "Highest CE writers" in html
    for strike in ("24,000", "24,500", "52,000", "53,000"):
        assert f'data-field="strike">{strike}<' in html
    assert "Expiry <span data-field=\"expiry\">02 Dec" in html
    assert "+12.5 L" in html and "-3.0 L" in html          # OI change today


def test_oi_writers_json(tmp_path):
    data = client(tmp_path=tmp_path).get("/api/intraday/indices").get_json()
    nifty, bank = data["rows"]
    assert nifty["oi"]["pe"]["strike"] == "24,000" and nifty["oi"]["ce"]["strike"] == "24,500"
    assert nifty["oi"]["pe"]["oi"] == "89.6 L"  # 9L + 80L peak + 6 strikes x 10k and nifty["oi"]["pe"]["tone"] == "up"
    assert nifty["oi"]["pcr"] == "0.90" and nifty["oi"]["expiry"] == "02 Dec"
    assert bank["oi"]["pe"]["strike"] == "52,000" and bank["oi"]["ce"]["strike"] == "53,000"


def test_oi_peak_at_edge_is_flagged():
    chain = _chain(24310.5, 50, pe_peak=23800, ce_peak=24800, n=10)  # strikes 23800..24800
    oi = vm.build_oi_writers(chain)
    assert oi["pe"]["strike"] == 23800 and oi["pe"]["edge"]
    assert oi["ce"]["strike"] == 24800 and oi["ce"]["edge"]


BROKEN_CHAINS = {
    "error": {"s": "error", "code": -300, "message": "Please provide a valid symbol"},
    "none": None,
    "empty": {"s": "ok", "data": {}},
    "junk_rows": {"s": "ok", "data": {"optionsChain": [None, "x", {"strike_price": "abc", "option_type": "PE"},
                                                       {"strike_price": 24000, "option_type": "PE", "oi": None}],
                                      "expiryData": "bad", "callOi": 0}},
}


@pytest.mark.parametrize("case", BROKEN_CHAINS)
def test_oi_failures_never_break_the_index_card(case, tmp_path):
    svc = FakeService({**REAL, "optionchain": BROKEN_CHAINS[case]})
    c = client(svc, tmp_path)
    r = c.get("/intraday")
    assert r.status_code == 200 and "24,310.50" in r.get_data(as_text=True)   # price still shown
    data = c.get("/api/intraday/indices").get_json()
    assert data["rows"][0]["oi"]["pe"] is None and data["rows"][0]["oi"]["error"]


# ---------------------------------------------------------------- swing tab
def test_swing_tab_renders(tmp_path):
    c = client(tmp_path=tmp_path)
    html = c.get("/swing").get_data(as_text=True)
    assert "Daily Chart for Swing" in html and 'href="/swing" class="active"' in html
    assert "Daily close of 26 Nov 2026" in html and "levels for Nov 2026" in html
    assert "M&amp;M" in html and "3,052.50" in html and "+0.41%" in html and "Month-H5" in html
    assert "NSE%3AM_M" in html                     # TradingView link escapes & as _
    assert "SBIN" in html and "-0.25%" in html and "Month-L5" in html
    assert "js/swing.js" in html
    assert 'href="/swing"' in c.get("/").get_data(as_text=True)


def test_swing_empty_and_running_states(tmp_path):
    empty = FakeSwing({**FakeSwing().snap, "rows": []})
    html = client(tmp_path=tmp_path, swing=empty).get("/swing").get_data(as_text=True)
    assert "No Nifty 500 stock closed within 0.5%" in html
    first = FakeSwing({**FakeSwing().snap, "rows": [], "session": None, "month": None, "generated_at": None,
                       "running": True, "status": "Loading monthly levels (12/500)", "progress": [12, 500]})
    html = client(tmp_path=tmp_path, swing=first).get("/swing").get_data(as_text=True)
    assert "Loading monthly levels" in html and 'data-running="true"' in html and "disabled" in html


def test_swing_run_now(tmp_path):
    assert client(tmp_path=tmp_path).post("/api/swing/run").status_code == 303
    busy = client(tmp_path=tmp_path, swing=FakeSwing(can_run=False))
    r = busy.post("/api/swing/run")
    assert r.status_code == 409
    assert client(tmp_path=tmp_path).get("/api/swing").get_json()["rows"][0]["symbol"] == "M&M"
