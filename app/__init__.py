"""Trade_web Flask application."""

from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlparse

from flask import Flask, abort, jsonify, redirect, render_template, request, url_for
from jinja2 import StrictUndefined, Undefined
from werkzeug.exceptions import HTTPException

from . import viewmodels as vm
from .config import CredentialsError
from .fyers_service import IST, FyersAuthError, FyersService
from .history import BankNiftyMonthly, ExpiryHistory, NiftyWeekly
from .index_trade import IndexTrader
from .notify import Telegram, TelegramError
from .scanner import Scanner
from .swing import SwingScanner

__version__ = "1.0.1"

BASE_DIR = Path(__file__).resolve().parent.parent
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}


def allowed_hosts() -> set[str]:
    """This computer, plus any public names in TRADE_WEB_ALLOWED_HOSTS (comma-separated).

    Only set on a server behind the HTTPS proxy (see deploy/godaddy-vps); unset = local only.
    """
    extra = os.environ.get("TRADE_WEB_ALLOWED_HOSTS", "")
    return ALLOWED_HOSTS | {h.strip().lower() for h in extra.split(",") if h.strip()}
log = logging.getLogger("trade_web")


# ------------------------------------------------------------------ filters
def _is_blank(value) -> bool:
    return value is None or isinstance(value, Undefined) or value == ""


def _mask(value, keep: int = 4) -> str:
    if _is_blank(value):
        return "-"
    value = str(value)
    return "•" * max(len(value) - keep, 0) + value[-keep:]


def _inr(value, signed: bool = False) -> str:
    return _amount(value, signed=signed, symbol="₹")


def _points(value, signed: bool = False) -> str:
    """Index level / point change: Indian grouping, no currency symbol."""
    return _amount(value, signed=signed, symbol="")


def _amount(value, signed: bool = False, symbol: str = "") -> str:
    if _is_blank(value):
        return "-"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "-"
    sign = "-" if num < 0 else ("+" if signed and num > 0 else "")
    whole, frac = f"{abs(num):.2f}".split(".")
    # Indian digit grouping: 12,34,56,789.00
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups) + "," + tail
    return f"{sign}{symbol}{whole}.{frac}"


def _qty(value) -> str:
    if _is_blank(value):
        return "-"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "-"
    return f"{int(num):,}" if num.is_integer() else f"{num:,.2f}"


def _oi(value, signed: bool = False) -> str:
    """Open interest in Indian units: 1.23 Cr, 45.6 L, 12,500."""
    if _is_blank(value):
        return "-"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "-"
    sign = "-" if num < 0 else ("+" if signed and num > 0 else "")
    a = abs(num)
    if a >= 1e7:
        text = f"{a / 1e7:.2f} Cr"
    elif a >= 1e5:
        text = f"{a / 1e5:.1f} L"
    else:
        text = f"{int(round(a)):,}"
    return sign + text


def _strike(value) -> str:
    if _is_blank(value):
        return "-"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "-"
    return f"{num:,.0f}" if num.is_integer() else f"{num:,.2f}"


def _pct(value) -> str:
    if _is_blank(value):
        return ""
    try:
        return f"{float(value):+.2f}%"
    except (TypeError, ValueError):
        return ""


def _tone(value) -> str:
    """CSS class for a P&L number."""
    if _is_blank(value):
        return ""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return ""
    return "up" if num > 0 else "down" if num < 0 else ""


def _yesno(value) -> str:
    return "-" if _is_blank(value) else ("Yes" if value else "No")


# ------------------------------------------------------------------ logging
def _setup_logging(log_dir: Path) -> None:
    root = logging.getLogger()
    log_file = str((log_dir / "app.log").resolve())
    ours = [h for h in root.handlers if getattr(h, "_trade_web", False)]
    if any(getattr(h, "baseFilename", None) == log_file for h in ours):
        return  # already logging to this folder
    for h in ours:  # switching folders (only happens in tests)
        root.removeHandler(h)
        h.close()
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    file_handler = RotatingFileHandler(log_dir / "app.log", maxBytes=1_000_000, backupCount=5,
                                       encoding="utf-8")
    console = logging.StreamHandler()
    for h in (file_handler, console):
        h.setFormatter(fmt)
        h._trade_web = True
        root.addHandler(h)
    root.setLevel(logging.INFO)
    for noisy in ("urllib3", "werkzeug", "waitress.queue"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# ------------------------------------------------------------------ app
def _market_open(now: datetime) -> bool:
    mins = now.hour * 60 + now.minute
    return now.weekday() < 5 and 9 * 60 + 15 <= mins <= 15 * 60 + 30


def create_app(service: FyersService | None = None, *, strict_templates: bool = False,
               log_dir: Path | None = None, scanner: Scanner | None = None,
               swing: SwingScanner | None = None, nifty_weekly: ExpiryHistory | None = None,
               banknifty_monthly: ExpiryHistory | None = None, index_trader: IndexTrader | None = None,
               telegram: Telegram | None = None, start_background: bool = False) -> Flask:
    log_dir = log_dir or BASE_DIR / "logs"
    _setup_logging(log_dir)

    app = Flask(__name__)
    app.config.update(JSON_SORT_KEYS=False, TEMPLATES_AUTO_RELOAD=False)
    # Tests render with StrictUndefined so a template can never reference a
    # key the view models don't provide.
    app.jinja_env.undefined = StrictUndefined if strict_templates else Undefined
    app.jinja_env.filters.update(inr=_inr, points=_points, oi=_oi, strike=_strike, mask=_mask,
                                 qty=_qty, pct=_pct, tone=_tone, yesno=_yesno)

    svc = service or FyersService(credentials_file=BASE_DIR, data_dir=BASE_DIR / "data", log_dir=log_dir)
    app.extensions["fyers"] = svc
    scan = scanner or Scanner(svc, BASE_DIR / "data")
    app.extensions["scanner"] = scan
    swing_scan = swing or SwingScanner(svc, BASE_DIR / "data")
    app.extensions["swing"] = swing_scan
    # History products, in sub-tab order (key -> tracker)
    trackers: dict[str, ExpiryHistory] = {}
    for tracker in (nifty_weekly or NiftyWeekly(svc, BASE_DIR / "data"),
                    banknifty_monthly or BankNiftyMonthly(svc, BASE_DIR / "data")):
        trackers[tracker.product.key] = tracker
    app.extensions["history"] = trackers
    tg = telegram or Telegram(BASE_DIR)
    app.extensions["telegram"] = tg
    if tg.enabled:
        log.info("Telegram alerts on (chat %s)", tg.config.chat_hint)
    trader = index_trader or IndexTrader(svc, BASE_DIR / "data", notifier=tg)
    app.extensions["index_trader"] = trader
    if start_background:
        scan.start()
        swing_scan.start()
        trader.start()
        for tracker in trackers.values():
            tracker.start()

    def index_quotes() -> dict:
        # Shared, short-lived cache: any number of open tabs costs at most
        # 4 Data-API calls a minute during market hours (1 per 5 min otherwise).
        max_age = 15 if _market_open(datetime.now(IST)) else 300
        return svc.cached_quotes([i["symbol"] for i in vm.INDICES], max_age=max_age)

    # ---- security ----------------------------------------------------
    hosts = allowed_hosts()

    @app.before_request
    def guard():
        # Only answer requests addressed to this computer or its configured public
        # name (blocks DNS-rebinding).
        if request.host.split(":")[0].lower() not in hosts:
            abort(400)
        # State-changing requests must come from this app's own pages (blocks CSRF).
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            # Browsers send Sec-Fetch-Site on every request and pages can't fake it - the
            # reliable signal. (Origin alone isn't: under some referrer policies a browser
            # sends "Origin: null" even for the app's own forms.)
            site = request.headers.get("Sec-Fetch-Site")
            if site is not None:
                if site != "same-origin":
                    abort(403)
            else:  # older browsers / scripts: fall back to Origin or Referer
                origin = request.headers.get("Origin") or request.headers.get("Referer")
                if origin and (origin == "null" or urlparse(origin).netloc != request.host):
                    abort(403)

    @app.after_request
    def headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        # same-origin: the app's own forms carry their real Origin; links to other sites
        # (e.g. TradingView) still send no referrer.
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Content-Security-Policy",
                                "default-src 'self'; img-src 'self' data:; style-src 'self'; "
                                "script-src 'self'; frame-ancestors 'none'; form-action 'self'")
        if request.endpoint != "static":
            resp.headers["Cache-Control"] = "no-store"  # account data must not be cached
        return resp

    # ---- error pages -------------------------------------------------
    def error_page(title: str, message: str, status: int, *, retry: bool = True, ref: str | None = None):
        return render_template("error.html", title=title, error=message, retry=retry, ref=ref), status

    @app.errorhandler(HTTPException)
    def http_error(exc: HTTPException):
        if request.path.startswith("/api/"):
            return jsonify({"s": "error", "message": exc.description}), exc.code
        return error_page(f"{exc.code} {exc.name}", exc.description or "", exc.code or 500, retry=False)

    @app.errorhandler(Exception)
    def unexpected(exc: Exception):
        ref = uuid.uuid4().hex[:8]
        log.exception("Unhandled error [ref %s] on %s", ref, request.path)
        if request.path.startswith("/api/"):
            return jsonify({"s": "error", "message": "Internal error", "ref": ref}), 500
        return error_page("Something went wrong",
                          f"{type(exc).__name__}: {exc}", 500, ref=ref)

    # ---- pages -------------------------------------------------------
    @app.route("/")
    def dashboard():
        try:
            profile = vm.build_profile(svc.profile())
            funds = vm.build_funds(svc.funds())
            holdings = vm.build_holdings(svc.holdings())
            positions = vm.build_positions(svc.positions())
        except (CredentialsError, FyersAuthError) as exc:
            return error_page("Couldn't connect to Fyers", str(exc), 502)
        return render_template(
            "dashboard.html",
            profile=profile, funds=funds, holdings=holdings, positions=positions,
            token_created_at=svc.token_created_at(),
            updated_at=datetime.now(IST).strftime("%I:%M:%S %p"),
        )

    def index_data() -> dict:
        data = vm.build_index_quotes(index_quotes())
        # Exchange OI updates every few minutes: refresh the chain at most every 3 min.
        max_age = 180 if _market_open(datetime.now(IST)) else 1800
        for row in data["rows"]:
            chain = svc.cached_optionchain(row["symbol"], max_age=max_age)
            row["oi"] = vm.build_oi_writers(chain)
        return data

    def oi_json(oi: dict) -> dict:
        def side(b):
            if not b:
                return None
            return {"strike": _strike(b["strike"]), "oi": _oi(b["oi"]),
                    "oich": _oi(b["oich"], signed=True), "tone": _tone(b["oich"]),
                    "edge": bool(b.get("edge"))}
        return {"error": oi["error"], "expiry": oi["expiry"],
                "pcr": f"{oi['pcr']:.2f}" if oi["pcr"] is not None else "-",
                "pe": side(oi["pe"]), "ce": side(oi["ce"])}

    @app.route("/intraday")
    def intraday():
        try:
            indices = index_data()
        except (CredentialsError, FyersAuthError) as exc:
            return error_page("Couldn't connect to Fyers", str(exc), 502)
        return render_template("intraday.html", indices=indices,
                               updated_at=datetime.now(IST).strftime("%I:%M:%S %p"))

    @app.get("/api/intraday/indices")
    def intraday_indices():
        """Live index quotes for the Intraday page's auto-refresh (pre-formatted)."""
        try:
            data = index_data()
        except (CredentialsError, FyersAuthError) as exc:
            return jsonify({"s": "error", "message": str(exc)}), 502
        rows = [{
            "key": r["key"],
            "price": _points(r["price"]),
            "change": _points(r["change"], signed=True),
            "change_pct": _pct(r["change_pct"]) or "-",
            "tone": _tone(r["change"] if r["change"] is not None else r["change_pct"]),
            "open": _points(r["open"]), "high": _points(r["high"]),
            "low": _points(r["low"]), "prev_close": _points(r["prev_close"]),
            "error": r["error"],
            "oi": oi_json(r["oi"]),
        } for r in data["rows"]]
        return jsonify({"s": "error" if data["error"] else "ok", "message": data["error"],
                        "rows": rows, "updated_at": datetime.now(IST).strftime("%I:%M:%S %p")})

    @app.get("/api/intraday/scan")
    def intraday_scan():
        """Day H5 / Day L5 lists (from the background scanner - no Fyers call here)."""
        snap = scan.snapshot()
        snap["usage"] = svc.api_usage()["data"] if hasattr(svc, "api_usage") else None
        return jsonify(snap)

    @app.get("/intraday/index-trade")
    def index_trade():
        test = request.args.get("telegram_test", "")[:300]
        return render_template("index_trade.html", trade=trader.snapshot(), telegram=tg.status(), test=test)

    @app.get("/api/intraday/index-trade")
    def index_trade_api():
        return jsonify({**trader.snapshot(), "telegram": tg.status()})

    @app.post("/telegram/test")
    def telegram_test():
        """Re-read telegram.txt (no restart needed) and send a test message."""
        tg.reload()
        try:
            tg.send_now("✅ <b>Trade Web</b> test alert - Index intraday trade alerts will arrive here.")
            result = "ok"
        except TelegramError as exc:
            result = str(exc)
        return redirect(url_for("index_trade", telegram_test=result), code=303)

    @app.route("/swing")
    def swing_page():
        return render_template("swing.html", swing=swing_scan.snapshot(), near_pct=0.5)

    @app.get("/api/swing")
    def swing_api():
        return jsonify(swing_scan.snapshot())

    @app.post("/api/swing/run")
    def swing_run():
        if swing_scan.request_run():
            return redirect(url_for("swing_page"), code=303)
        abort(409, "A run is already in progress, or the market is open (runs after 16:00 IST).")

    # ---- History ----------------------------------------------------
    def history_data(tracker: ExpiryHistory) -> dict:
        """Saved expiries, plus the current price of the open series' two contracts."""
        data = tracker.snapshot()
        live = {"pe": None, "ce": None, "at": None, "error": None}
        row = data["open"]
        if row and row["pe"]["symbol"] and row["ce"]["symbol"]:
            max_age = 60 if _market_open(datetime.now(IST)) else 900
            try:
                resp = svc.cached_quotes([row["pe"]["symbol"], row["ce"]["symbol"]], max_age=max_age)
            except (CredentialsError, FyersAuthError) as exc:
                resp = {"s": "error", "message": str(exc).splitlines()[0]}
            prices = {}
            for item in (resp.get("d") or []) if isinstance(resp, dict) else []:
                v = item.get("v") if isinstance(item, dict) and isinstance(item.get("v"), dict) else {}
                if item.get("s", "ok") == "ok":
                    prices[item.get("n")] = vm.num(v, "lp", "ltp")
            live["pe"], live["ce"] = prices.get(row["pe"]["symbol"]), prices.get(row["ce"]["symbol"])
            live["error"] = None if prices else vm.api_error(resp) or "Price unavailable"
            live["at"] = datetime.now(IST).strftime("%I:%M %p")
        data["live"] = live
        return data

    def tracker_for(key: str) -> ExpiryHistory:
        if key not in trackers:
            abort(404, "Unknown history page")
        return trackers[key]

    @app.get("/history")
    def history():
        return redirect(url_for("history_page", key=next(iter(trackers))))

    @app.get("/history/<key>")
    def history_page(key: str):
        tracker = tracker_for(key)
        tabs = [{"key": k, "label": t.product.tab} for k, t in trackers.items()]
        return render_template("expiry_history.html", product=tracker.product, cycle=tracker.cycle.name,
                               tabs=tabs, weekly=history_data(tracker))

    @app.get("/api/history/<key>")
    def history_api(key: str):
        return jsonify(history_data(tracker_for(key)))

    @app.post("/reconnect")
    def reconnect():
        svc.clear_token()
        return redirect(url_for("dashboard"), code=303)

    @app.get("/favicon.ico")
    def favicon():
        return redirect(url_for("static", filename="favicon.svg"), code=301)

    @app.get("/health")
    def health():
        return jsonify({"status": "ok", "version": __version__, "fyers_connected": svc.is_connected(),
                        "token_created_at": svc.token_created_at()})

    @app.get("/api/<name>")
    def api(name: str):
        calls = {"profile": svc.profile, "funds": svc.funds,
                 "holdings": svc.holdings, "positions": svc.positions}
        if name not in calls:
            abort(404, "Unknown endpoint")
        try:
            return jsonify(calls[name]())
        except (CredentialsError, FyersAuthError) as exc:
            return jsonify({"s": "error", "message": str(exc)}), 502

    return app
