"""FyersService behaviour without touching the network."""

import requests

from app import fyers_service as fs

CREDS = """fy_id = XA12345
app_id = ABCD1234EF-100
secret_key = S
redirect_uri = https://trade.fyers.in/api-login/redirect-uri/index.html
totp_key = JBSWY3DPEHPK3PXPJBSWY3DPEH
pin = 1234
"""


class FakeModel:
    def __init__(self, token, responses):
        self.token = token
        self.responses = responses

    def get_profile(self):
        r = self.responses.get(self.token, {"s": "ok"})
        if isinstance(r, Exception):
            raise r
        return r

    funds = get_profile


def make_service(tmp_path, monkeypatch, logins, responses=None):
    (tmp_path / "fyersLogin.txt").write_text(CREDS)
    tokens = iter(logins)

    def fake_login(creds):
        t = next(tokens)
        if isinstance(t, Exception):
            raise t
        return t

    monkeypatch.setattr(fs, "generate_access_token", fake_login)
    svc = fs.FyersService(tmp_path, tmp_path / "data", tmp_path / "logs")
    monkeypatch.setattr(svc, "_build_model", lambda app_id, tok: FakeModel(tok, responses or {}))
    return svc


def test_token_is_cached_and_reused(tmp_path, monkeypatch):
    svc = make_service(tmp_path, monkeypatch, ["T1"])
    assert svc.funds()["s"] == "ok"
    svc2 = make_service(tmp_path, monkeypatch, [AssertionError("should not log in again")])
    assert svc2.funds()["s"] == "ok"  # loaded from data/access_token.json


def test_expired_token_triggers_one_relogin(tmp_path, monkeypatch):
    svc = make_service(tmp_path, monkeypatch, ["NEW"],
                       {"OLD": {"s": "error", "code": -16, "message": "token expired"}})
    svc._model = FakeModel("OLD", {"OLD": {"s": "error", "code": -16}})
    assert svc.funds()["s"] == "ok"
    assert svc._model.token == "NEW"


def test_login_failure_cooldown(tmp_path, monkeypatch):
    svc = make_service(tmp_path, monkeypatch, [fs.FyersAuthError("Verify PIN: bad"), "T2"])
    for _ in range(2):
        try:
            svc.funds()
        except fs.FyersAuthError as e:
            err = str(e)
    assert "bad" in err and "Try again" in err  # 2nd call didn't hit Fyers again
    svc.clear_token()  # "Try again" button
    assert svc.funds()["s"] == "ok"


def test_network_errors_become_error_dicts(tmp_path, monkeypatch):
    svc = make_service(tmp_path, monkeypatch, ["T"], {"T": requests.ConnectionError("down")})
    r = svc.funds()
    assert r["s"] == "error" and "Network error" in r["message"]


def test_timeout_is_applied_to_sdk_session():
    s = requests.Session()
    seen = {}
    s.request = lambda *a, **k: seen.update(k)
    fs._harden_session(s)
    s.request("GET", "https://example.com")
    assert seen["timeout"] == fs.API_TIMEOUT


def test_quotes_batches_of_50_and_uses_data_limit(tmp_path, monkeypatch):
    svc = make_service(tmp_path, monkeypatch, ["T"])
    sent = []

    def fake_quotes(self, data):
        sent.append(data["symbols"].split(","))
        return {"s": "ok", "d": [{"n": sym} for sym in data["symbols"].split(",")]}

    FakeModel.quotes = fake_quotes
    syms = [f"NSE:S{i}-EQ" for i in range(120)]
    r = svc.quotes(syms)
    assert [len(b) for b in sent] == [50, 50, 20]
    assert [x["n"] for x in r["d"]] == syms
    assert svc.api_usage()["data"]["used_today"] == 3


def test_cached_quotes_saves_calls(tmp_path, monkeypatch):
    svc = make_service(tmp_path, monkeypatch, ["T"])
    calls = []
    FakeModel.quotes = lambda self, data: calls.append(1) or {"s": "ok", "d": []}
    for _ in range(5):
        svc.cached_quotes(["NSE:NIFTY50-INDEX"], max_age=60)
    assert len(calls) == 1


def test_history_request_shape(tmp_path, monkeypatch):
    svc = make_service(tmp_path, monkeypatch, ["T"])
    FakeModel.history = lambda self, data: {"s": "ok", "asked": data}
    r = svc.history("NSE:SBIN-EQ", "5", "2026-11-26", "2026-11-26")
    assert r["asked"] == {"symbol": "NSE:SBIN-EQ", "resolution": "5", "date_format": "1",
                          "range_from": "2026-11-26", "range_to": "2026-11-26", "cont_flag": "1"}


def test_local_daily_budget_stops_calls(tmp_path, monkeypatch):
    svc = make_service(tmp_path, monkeypatch, ["T"])
    FakeModel.quotes = lambda self, data: {"s": "ok", "d": []}
    svc.limiters["data"]._day_count = svc.limiters["data"].limits.per_day
    r = svc.quotes(["NSE:X-EQ"], wait=0)
    assert r["s"] == "error" and r["code"] == -429 and "budget" in r["message"]


def test_optionchain_request_and_cache(tmp_path, monkeypatch):
    svc = make_service(tmp_path, monkeypatch, ["T"])
    sent = []
    FakeModel.optionchain = lambda self, data: sent.append(data) or {"s": "ok", "data": {}}
    for _ in range(3):
        svc.cached_optionchain("NSE:NIFTY50-INDEX", max_age=180)
    assert sent == [{"symbol": "NSE:NIFTY50-INDEX", "strikecount": 50, "timestamp": ""}]
    assert svc.api_usage()["data"]["used_today"] == 1
