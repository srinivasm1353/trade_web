"""Fyers TOTP login and a small wrapper around the Fyers API v3 client.

Login flow (no browser needed):
  1. send_login_otp_v2  -> request_key
  2. verify_otp (TOTP)  -> request_key
  3. verify_pin_v2      -> trade token
  4. api/v3/token       -> auth_code
  5. SessionModel.generate_token(auth_code) -> access_token

The access token is cached in data/access_token.json and reused for the same
day. Fyers tokens expire daily, so a fresh login happens each morning.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pyotp
import requests
from fyers_apiv3 import fyersModel
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .config import FyersCredentials, load_credentials
from .ratelimit import make_limiters

log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
VAGATOR = "https://api-t2.fyers.in/vagator/v2"
TOKEN_URL = "https://api-t1.fyers.in/api/v3/token"


class FyersAuthError(Exception):
    """Raised when any step of the Fyers login fails."""


def _b64(value: str) -> str:
    return base64.b64encode(str(value).encode()).decode()


def _post(session: requests.Session, url: str, payload: dict, step: str, headers: dict | None = None) -> dict:
    try:
        resp = session.post(url, json=payload, headers=headers, timeout=20)
    except requests.RequestException as exc:
        raise FyersAuthError(f"{step}: network error - {exc}") from exc
    try:
        data = resp.json()
    except ValueError as exc:
        raise FyersAuthError(f"{step}: unexpected response (HTTP {resp.status_code})") from exc
    if resp.status_code >= 400 and resp.status_code != 308:
        raise FyersAuthError(f"{step}: {data.get('message') or data}")
    return data


def _fresh_totp(secret: str) -> str:
    """Return a TOTP that won't expire mid-request."""
    remaining = 30 - (time.time() % 30)
    if remaining < 5:
        time.sleep(remaining + 0.5)
    try:
        return pyotp.TOTP(secret).now()
    except (ValueError, TypeError) as exc:
        raise FyersAuthError(f"totp_key in fyersLogin.txt is not a valid TOTP secret ({exc})") from exc


def generate_access_token(creds: FyersCredentials) -> str:
    s = requests.Session()

    d = _post(s, f"{VAGATOR}/send_login_otp_v2", {"fy_id": _b64(creds.fy_id), "app_id": "2"}, "Send login OTP")
    if "request_key" not in d:
        raise FyersAuthError(f"Send login OTP: {d.get('message') or d}")

    d = _post(s, f"{VAGATOR}/verify_otp",
              {"request_key": d["request_key"], "otp": _fresh_totp(creds.totp_key)}, "Verify TOTP")
    if "request_key" not in d:
        raise FyersAuthError(f"Verify TOTP: {d.get('message') or d} (check totp_key)")

    d = _post(s, f"{VAGATOR}/verify_pin_v2",
              {"request_key": d["request_key"], "identity_type": "pin", "identifier": _b64(creds.pin)},
              "Verify PIN")
    trade_token = (d.get("data") or {}).get("access_token")
    if not trade_token:
        raise FyersAuthError(f"Verify PIN: {d.get('message') or d} (check pin)")

    payload = {
        "fyers_id": creds.fy_id,
        "app_id": creds.app_id_short,
        "redirect_uri": creds.redirect_uri,
        "appType": creds.app_type,
        "code_challenge": "",
        "state": "trade_web",
        "scope": "",
        "nonce": "",
        "response_type": "code",
        "create_cookie": True,
    }
    d = _post(s, TOKEN_URL, payload, "Get auth code", headers={"Authorization": f"Bearer {trade_token}"})
    auth_code = None
    url = d.get("Url") or d.get("url") or (d.get("data") or {}).get("url")
    if url:
        auth_code = parse_qs(urlparse(url).query).get("auth_code", [None])[0]
    auth_code = auth_code or (d.get("data") or {}).get("auth")
    if not auth_code:
        raise FyersAuthError(f"Get auth code: {d.get('message') or d} (check app_id / redirect_uri)")

    session = fyersModel.SessionModel(
        client_id=creds.app_id,
        secret_key=creds.secret_key,
        redirect_uri=creds.redirect_uri,
        response_type="code",
        grant_type="authorization_code",
    )
    session.set_token(auth_code)
    resp = session.generate_token()
    token = resp.get("access_token")
    if not token:
        raise FyersAuthError(f"Generate access token: {resp.get('message') or resp} (check secret_key)")
    return token


API_TIMEOUT = 15            # seconds per Fyers API request
LOGIN_RETRY_COOLDOWN = 60   # seconds before an automatic retry after a failed login
TOKEN_ERROR_CODES = {-8, -15, -16, -17, -300, -352, 401}


def _harden_session(session: requests.Session) -> None:
    """Give the SDK's requests session a timeout and safe retries on GETs."""
    retry = Retry(total=2, connect=2, read=1, backoff_factor=0.5,
                  status_forcelist=(502, 503, 504), allowed_methods=frozenset({"GET"}))
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    original = session.request

    def request_with_timeout(*args, **kwargs):
        kwargs.setdefault("timeout", API_TIMEOUT)
        return original(*args, **kwargs)

    session.request = request_with_timeout


class FyersService:
    """Holds a logged-in FyersModel and refreshes it when needed. Thread-safe."""

    def __init__(self, credentials_file: Path, data_dir: Path, log_dir: Path):
        self.credentials_file = credentials_file
        self.token_file = data_dir / "access_token.json"
        self.log_dir = log_dir
        data_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._model: fyersModel.FyersModel | None = None
        self._creds: FyersCredentials | None = None
        self._login_error: Exception | None = None
        self._login_failed_at = 0.0
        self.limiters = make_limiters(data_dir)
        self._quote_cache: dict[str, tuple[float, dict]] = {}
        self._quote_cache_lock = threading.Lock()

    # ---- token cache -------------------------------------------------
    def _read_cached_token(self, app_id: str) -> str | None:
        try:
            data = json.loads(self.token_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        today = datetime.now(IST).date().isoformat()
        if isinstance(data, dict) and data.get("app_id") == app_id and data.get("date") == today:
            return data.get("access_token")
        return None

    def _write_cached_token(self, app_id: str, token: str) -> None:
        now = datetime.now(IST)
        payload = json.dumps({
            "app_id": app_id,
            "access_token": token,
            "date": now.date().isoformat(),
            "created_at": now.isoformat(timespec="seconds"),
        }, indent=2)
        tmp = self.token_file.with_suffix(".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, self.token_file)  # atomic: never leaves a half-written file

    def clear_token(self) -> None:
        """Forget the current session; the next request logs in again immediately."""
        with self._lock:
            self._model = None
            self._login_error = None
            self._login_failed_at = 0.0
            self.token_file.unlink(missing_ok=True)

    # ---- client ------------------------------------------------------
    def _build_model(self, app_id: str, token: str) -> fyersModel.FyersModel:
        model = fyersModel.FyersModel(client_id=app_id, token=token, is_async=False,
                                      log_path=str(self.log_dir))
        session = getattr(getattr(model, "service", None), "session", None)
        if isinstance(session, requests.Session):
            _harden_session(session)
        return model

    def is_connected(self) -> bool:
        return self._model is not None

    def get_model(self, force_login: bool = False) -> fyersModel.FyersModel:
        with self._lock:
            if self._model is not None and not force_login:
                return self._model

            # Don't hammer Fyers with logins after a failure: wrong PIN/TOTP
            # attempts can get the account temporarily blocked.
            waited = time.monotonic() - self._login_failed_at
            if self._login_error is not None and waited < LOGIN_RETRY_COOLDOWN:
                raise FyersAuthError(
                    f"{self._login_error}\n\n(Last login failed {int(waited)}s ago. "
                    "Fix the problem, then click Try again.)"
                )

            try:
                self._creds = load_credentials(self.credentials_file)
                app_id = self._creds.app_id

                if not force_login:
                    cached = self._read_cached_token(app_id)
                    if cached:
                        model = self._build_model(app_id, cached)
                        if self._safe(model, "get_profile").get("s") == "ok":
                            log.info("Using cached Fyers access token")
                            self._model = model
                            return model

                log.info("Logging in to Fyers with TOTP")
                token = generate_access_token(self._creds)
                self._write_cached_token(app_id, token)
                self._model = self._build_model(app_id, token)
                self._login_error = None
                log.info("Fyers login successful")
                return self._model
            except Exception as exc:
                self._model = None
                self._login_error = exc
                self._login_failed_at = time.monotonic()
                log.warning("Fyers login failed: %s", exc)
                raise

    def token_created_at(self) -> str | None:
        try:
            created = json.loads(self.token_file.read_text(encoding="utf-8")).get("created_at")
            return datetime.fromisoformat(created).strftime("%d %b %Y, %I:%M %p") if created else None
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    # ---- API calls ---------------------------------------------------
    @staticmethod
    def _safe(model: fyersModel.FyersModel, method: str, *args) -> dict:
        """Call one SDK method; never raises, always returns a dict."""
        try:
            resp = getattr(model, method)(*args)
        except requests.Timeout:
            return {"s": "error", "code": -1, "message": "Fyers did not respond in time"}
        except requests.RequestException as exc:
            return {"s": "error", "code": -1, "message": f"Network error: {type(exc).__name__}"}
        except Exception as exc:  # SDK bug or unexpected payload
            log.exception("Fyers %s failed", method)
            return {"s": "error", "code": -1, "message": f"{type(exc).__name__}: {exc}"}
        if not isinstance(resp, dict):
            return {"s": "error", "code": -1, "message": "Unexpected response from Fyers"}
        return resp

    def _call(self, method: str, *args, api: str = "user", wait: float = 120.0) -> dict:
        """Call an API method within the rate limits, logging in again once if the token expired.

        Login problems (bad credentials, Fyers down) raise CredentialsError or
        FyersAuthError; everything else comes back as an error dict.
        """
        limiter = self.limiters[api]

        def attempt(model):
            if not limiter.acquire(timeout=wait):
                if limiter.wait_time() == float("inf"):
                    msg = f"Daily Fyers {api}-API budget used ({limiter.limits.per_day} calls). Resets at midnight."
                else:
                    msg = "Waiting for Fyers rate limit - try again shortly"
                return {"s": "error", "code": -429, "message": msg, "local_limit": True}
            resp = self._safe(model, method, *args)
            message = str(resp.get("message", "")).lower()
            if resp.get("code") == -429 or (resp.get("s") != "ok" and "rate limit" in message):
                limiter.report_rate_limited()
            return resp

        resp = attempt(self.get_model())
        if resp.get("s") != "ok" and resp.get("code") in TOKEN_ERROR_CODES:
            log.info("Fyers token rejected (code %s) - logging in again", resp.get("code"))
            with self._lock:
                self._model = None
            resp = attempt(self.get_model(force_login=True))
        return resp

    def profile(self) -> dict:
        return self._call("get_profile")

    def funds(self) -> dict:
        return self._call("funds")

    def holdings(self) -> dict:
        return self._call("holdings")

    def positions(self) -> dict:
        return self._call("positions")

    # ---- market data (Data API limits) -------------------------------
    def quotes(self, symbols: list[str], wait: float = 120.0) -> dict:
        """Live quotes for any number of symbols (sent in batches of 50)."""
        merged: list = []
        for i in range(0, len(symbols), 50):
            resp = self._call("quotes", {"symbols": ",".join(symbols[i:i + 50])}, api="data", wait=wait)
            if resp.get("s") != "ok":
                return resp if not merged else {**resp, "d": merged, "partial": True}
            merged.extend(resp.get("d") or [])
        return {"s": "ok", "code": 200, "d": merged}

    def _cached(self, key: str, max_age: float, fetch) -> dict:
        """Reuse a recent successful answer so page refreshes don't spend the Data API budget."""
        with self._quote_cache_lock:
            hit = self._quote_cache.get(key)
            if hit and time.monotonic() - hit[0] < max_age:
                return hit[1]
            resp = fetch()
            if resp.get("s") == "ok":
                self._quote_cache[key] = (time.monotonic(), resp)
            elif hit:  # serve the last good answer rather than an error
                return {**hit[1], "stale": True}
            return resp

    def cached_quotes(self, symbols: list[str], max_age: float) -> dict:
        return self._cached("q:" + ",".join(symbols), max_age, lambda: self.quotes(symbols, wait=5.0))

    def optionchain(self, symbol: str, strikecount: int = 50, wait: float = 10.0) -> dict:
        """Option chain for the nearest expiry: up to 50 strikes either side of ATM."""
        return self._call("optionchain", {"symbol": symbol, "strikecount": strikecount, "timestamp": ""},
                          api="data", wait=wait)

    def cached_optionchain(self, symbol: str, max_age: float) -> dict:
        return self._cached("oc:" + symbol, max_age, lambda: self.optionchain(symbol))

    def history(self, symbol: str, resolution: str, date_from: str, date_to: str,
                wait: float = 120.0) -> dict:
        """Candles [[epoch, open, high, low, close, volume], ...]. Dates are YYYY-MM-DD."""
        return self._call("history", {
            "symbol": symbol, "resolution": resolution, "date_format": "1",
            "range_from": date_from, "range_to": date_to, "cont_flag": "1",
        }, api="data", wait=wait)

    def api_usage(self) -> dict:
        return {name: lim.usage() for name, lim in self.limiters.items()}
