"""Turn raw Fyers API responses into clean, fully-populated dicts for the templates.

Templates never read raw API payloads. Every key a template uses is always
present here, numbers are floats (or None when unknown), and alternative field
names used by different Fyers API versions are tried in order. A missing or
renamed field therefore shows as "-" on the page instead of crashing it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

# Fyers fund_limit ids (used when a title is missing or worded differently)
_FUND_IDS = {
    "total_balance": 1,
    "utilized": 2,
    "clear_balance": 3,
    "realized_pnl": 4,
    "collaterals": 5,
    "available": 10,
}
_FUND_TITLES = {
    "total_balance": ("total balance",),
    "utilized": ("utilized amount", "utilised amount", "used margin"),
    "clear_balance": ("clear balance",),
    "realized_pnl": ("realized profit and loss", "realised profit and loss", "realized p&l"),
    "collaterals": ("collaterals",),
    "available": ("available balance", "available margin"),
}


def num(data: Any, *keys: str) -> float | None:
    """First key in ``data`` holding something number-like, as a float."""
    if not isinstance(data, dict):
        return None
    for key in keys:
        value = data.get(key)
        if value is None or value == "" or isinstance(value, bool):
            continue
        try:
            return float(str(value).replace(",", ""))
        except (TypeError, ValueError):
            continue
    return None


def text(data: Any, *keys: str, default: str = "") -> str:
    if not isinstance(data, dict):
        return default
    for key in keys:
        value = data.get(key)
        if value not in (None, ""):
            return str(value)
    return default


def flag(data: Any, *keys: str) -> bool | None:
    if not isinstance(data, dict):
        return None
    for key in keys:
        if key in data and data[key] is not None:
            value = data[key]
            if isinstance(value, str):
                return value.strip().lower() in {"true", "yes", "1", "y", "enabled"}
            return bool(value)
    return None


def _total(values: list[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return sum(present) if present else None


def _pct(part: float | None, whole: float | None) -> float | None:
    if part is None or not whole:
        return None
    return part / whole * 100


def api_error(resp: Any) -> str | None:
    """Return an error message if a Fyers response is not a success."""
    if not isinstance(resp, dict):
        return "Unexpected response from Fyers"
    if resp.get("s") == "ok":
        return None
    msg = resp.get("message") or resp.get("msg") or "Request failed"
    code = resp.get("code")
    return f"{msg} (code {code})" if code not in (None, "") else str(msg)


def _list(resp: Any, *keys: str) -> list[dict]:
    if not isinstance(resp, dict):
        return []
    for key in keys:
        value = resp.get(key)
        if isinstance(value, list):
            return [row for row in value if isinstance(row, dict)]
    return []


def _overall(resp: Any) -> dict:
    value = resp.get("overall") if isinstance(resp, dict) else None
    return value if isinstance(value, dict) else {}


# ---------------------------------------------------------------- sections
def build_profile(resp: Any) -> dict:
    data = resp.get("data") if isinstance(resp, dict) else None
    data = data if isinstance(data, dict) else {}
    name = text(data, "name", "display_name", "fullName", default="Fyers account")
    return {
        "error": api_error(resp),
        "name": name,
        "initial": name[:1].upper() or "?",
        "fy_id": text(data, "fy_id", "fyId", "client_id", default="-"),
        "email": text(data, "email_id", "email", default="-"),
        "mobile": text(data, "mobile_number", "mobile"),
        "pan": text(data, "PAN", "pan"),
        "totp": flag(data, "totp"),
        "ddpi": flag(data, "ddpi_enabled", "ddpi"),
        "mtf": flag(data, "mtf_enabled", "mtf"),
    }


def build_funds(resp: Any) -> dict:
    rows = []
    by_key: dict[str, dict] = {}
    for item in _list(resp, "fund_limit", "fundLimit", "data"):
        row = {
            "id": item.get("id"),
            "title": text(item, "title", "name", default="-"),
            "equity": num(item, "equityAmount", "equity"),
            "commodity": num(item, "commodityAmount", "commodity"),
        }
        rows.append(row)
        title = row["title"].strip().lower()
        for key, titles in _FUND_TITLES.items():
            if key not in by_key and (title in titles or row["id"] == _FUND_IDS[key]):
                by_key[key] = row

    def eq(key: str) -> float | None:
        return by_key.get(key, {}).get("equity")

    return {
        "error": api_error(resp),
        "rows": rows,
        "cards": [
            {"label": "Total Balance", "value": eq("total_balance"), "signed": False},
            {"label": "Available Balance", "value": eq("available"), "signed": False},
            {"label": "Utilized Amount", "value": eq("utilized"), "signed": False},
            {"label": "Realized P&L", "value": eq("realized_pnl"), "signed": True},
        ],
    }


def build_holdings(resp: Any) -> dict:
    rows = []
    for item in _list(resp, "holdings", "data"):
        qty = num(item, "quantity", "qty", "remainingQuantity")
        avg = num(item, "costPrice", "avgPrice", "buyAvg")
        ltp = num(item, "ltp", "lastPrice")
        invested = qty * avg if qty is not None and avg is not None else None
        value = num(item, "marketVal", "marketValue")
        if value is None and qty is not None and ltp is not None:
            value = qty * ltp
        pl = num(item, "pl", "pnl", "profitLoss")
        if pl is None and value is not None and invested is not None:
            pl = value - invested
        rows.append({
            "symbol": text(item, "symbol", "tradingSymbol", default="-"),
            "qty": qty, "avg": avg, "ltp": ltp, "value": value, "pl": pl,
            "pl_pct": _pct(pl, invested),
        })

    o = _overall(resp)
    invested = num(o, "total_investment", "totalInvestment")
    if invested is None:
        invested = _total([r["qty"] * r["avg"] for r in rows if r["qty"] is not None and r["avg"] is not None])
    current = num(o, "total_current_value", "totalCurrentValue")
    if current is None:
        current = _total([r["value"] for r in rows])
    pl = num(o, "total_pl", "total_pnl", "totalPnl", "pl")
    if pl is None:
        pl = _total([r["pl"] for r in rows])
    pl_pct = num(o, "pnl_perc", "pnl_percent")
    if pl_pct is None:
        pl_pct = _pct(pl, invested)

    return {
        "error": api_error(resp),
        "rows": rows,
        "invested": invested,
        "current": current,
        "pl": pl,
        "pl_pct": pl_pct,
        "count": len(rows) if rows else int(num(o, "count_total") or 0),
    }


def build_positions(resp: Any) -> dict:
    rows = []
    for item in _list(resp, "netPositions", "positions", "data"):
        rows.append({
            "symbol": text(item, "symbol", "tradingSymbol", default="-"),
            "product": text(item, "productType", "product", default="-"),
            "qty": num(item, "netQty", "qty"),
            "avg": num(item, "netAvg", "avgPrice", "buyAvg"),
            "ltp": num(item, "ltp", "lastPrice"),
            "realized": num(item, "realized_profit", "realizedProfit"),
            "unrealized": num(item, "unrealized_profit", "unrealizedProfit"),
            "pl": num(item, "pl", "pnl"),
        })

    o = _overall(resp)
    pl = num(o, "pl_total", "total_pl", "pl")
    if pl is None:
        pl = _total([r["pl"] for r in rows])
    realized = num(o, "pl_realized")
    if realized is None:
        realized = _total([r["realized"] for r in rows])
    unrealized = num(o, "pl_unrealized")
    if unrealized is None:
        unrealized = _total([r["unrealized"] for r in rows])
    open_count = num(o, "count_open")
    if open_count is None:
        open_count = sum(1 for r in rows if r["qty"])

    return {
        "error": api_error(resp),
        "rows": rows,
        "pl": pl,
        "realized": realized,
        "unrealized": unrealized,
        "open_count": int(open_count),
    }


# ---------------------------------------------------------------- intraday
INDICES = (
    {"key": "nifty", "label": "NIFTY 50", "symbol": "NSE:NIFTY50-INDEX"},
    {"key": "banknifty", "label": "BANK NIFTY", "symbol": "NSE:NIFTYBANK-INDEX"},
)


def build_index_quotes(resp: Any, indices=INDICES) -> dict:
    """Spot price and day change for each index, from a Fyers quotes response."""
    error = api_error(resp)
    by_symbol: dict[str, dict] = {}
    for item in _list(resp, "d", "data"):
        symbol = text(item, "n", "symbol")
        if symbol:
            by_symbol[symbol.upper()] = item

    rows = []
    for idx in indices:
        item = by_symbol.get(idx["symbol"].upper(), {})
        v = item.get("v") if isinstance(item.get("v"), dict) else {}
        price = num(v, "lp", "ltp", "last_price")
        prev = num(v, "prev_close_price", "prev_close", "close_price")
        change = num(v, "ch", "change")
        if change is None and price is not None and prev:
            change = price - prev
        change_pct = num(v, "chp", "change_percent")
        if change_pct is None and change is not None and prev:
            change_pct = change / prev * 100
        row_error = None
        if item.get("s") not in (None, "ok"):
            row_error = text(v, "errmsg", "message", default="Quote unavailable")
        elif not item and not error:
            row_error = "Quote unavailable"
        rows.append({
            "key": idx["key"], "label": idx["label"], "symbol": idx["symbol"],
            "price": price, "change": change, "change_pct": change_pct,
            "open": num(v, "open_price", "open"), "high": num(v, "high_price", "high"),
            "low": num(v, "low_price", "low"), "prev_close": prev,
            "error": row_error,
        })
    return {"error": error, "rows": rows}


# ---------------------------------------------------------------- option writers
def build_oi_writers(resp: Any) -> dict:
    """Strikes with the highest Put and Call open interest (where writers are concentrated).

    Uses the nearest expiry from Fyers' option chain. Highest PE OI is commonly read
    as support, highest CE OI as resistance.
    """
    error = api_error(resp)
    data = resp.get("data") if isinstance(resp, dict) and isinstance(resp.get("data"), dict) else {}
    best: dict[str, dict | None] = {"PE": None, "CE": None}
    strikes = set()
    for row in data.get("optionsChain") or []:
        if not isinstance(row, dict):
            continue
        side = str(row.get("option_type") or "").upper()
        strike = num(row, "strike_price")
        oi = num(row, "oi")
        if side not in best or strike is None or strike <= 0 or oi is None:
            continue
        strikes.add(strike)
        if best[side] is None or oi > best[side]["oi"]:
            best[side] = {"strike": strike, "oi": oi, "oich": num(row, "oich"),
                          "oichp": num(row, "oichp"), "ltp": num(row, "ltp"), "edge": False,
                          "symbol": text(row, "symbol")}

    for b in best.values():
        # Highest OI on the edge of the fetched range may continue beyond it.
        if b and strikes and b["strike"] in (min(strikes), max(strikes)):
            b["edge"] = True

    expiry = ""
    exp = data.get("expiryData")
    if isinstance(exp, list) and exp and isinstance(exp[0], dict):
        raw = str(exp[0].get("date") or "")
        try:
            expiry = datetime.strptime(raw, "%d-%m-%Y").strftime("%d %b")
        except ValueError:
            expiry = raw
    call_oi, put_oi = num(data, "callOi"), num(data, "putOi")
    pcr = put_oi / call_oi if put_oi is not None and call_oi else None
    if not error and best["PE"] is None and best["CE"] is None:
        error = "No option data"
    return {"error": error, "expiry": expiry, "pe": best["PE"], "ce": best["CE"], "pcr": pcr}
