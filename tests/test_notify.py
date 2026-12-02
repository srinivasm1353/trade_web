"""Telegram alerts: settings, sending, retries, and the Index intraday trade alerts. No real network."""

import json
import time

import pytest
import requests

from app import index_trade as it
from app import notify
from app.notify import Telegram, TelegramError, load_config

from .test_app import FakeService, client
from .test_index_trade import BANK, NIFTY, WED, t, trader

TOKEN = "123456789:AAH" + "x" * 32
GOOD = f"# my bot\nbot_token = {TOKEN}\nchat_id: 987654321\n"


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = {"ok": True, "result": {}} if data is None else data

    def json(self):
        if isinstance(self._data, Exception):
            raise self._data
        return self._data


class FakeHTTP:
    """Stands in for requests.Session: records posts, answers from a script of responses."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.posts = []

    def post(self, url, json=None, timeout=None):
        self.posts.append({"url": url, "json": json, "timeout": timeout})
        a = self.answers.pop(0) if self.answers else Resp()
        if isinstance(a, Exception):
            raise a
        return a


def tg(tmp_path, http=None, text=GOOD, start=True):
    if text is not None:
        (tmp_path / "telegram.txt").write_text(text, encoding="utf-8")
    return Telegram(tmp_path, session=http or FakeHTTP(), start=start)


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(notify, "RETRY_DELAYS", (0.01, 0.01, 0.01))
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)


# ------------------------------------------------------------------ settings
def test_config_from_file(tmp_path):
    (tmp_path / "telegram.txt").write_text(GOOD, encoding="utf-8")
    cfg, problem = load_config(tmp_path)
    assert cfg.token == TOKEN and cfg.chat_id == "987654321" and problem == ""
    assert cfg.chat_hint == "…4321"


@pytest.mark.parametrize("text, ok", [
    (f'TELEGRAM_BOT_TOKEN="{TOKEN}"\nTELEGRAM_CHAT_ID=-1001234567890\n', True),   # .env style, group chat
    (f"token: {TOKEN}\nchat: @my_channel\n", True),
    (f"bot_token = {TOKEN}\n", False),                                         # no chat id
    ("bot_token = abc\nchat_id = 123456\n", False),                            # not a BotFather token
    (f"bot_token = {TOKEN}\nchat_id = my chat\n", False),
    ("", False),
])
def test_config_validation(tmp_path, text, ok):
    (tmp_path / "telegram.txt").write_text(text, encoding="utf-8")
    cfg, problem = load_config(tmp_path)
    assert (cfg is not None) == ok
    assert ok or problem


def test_config_missing_and_env_override(tmp_path, monkeypatch):
    cfg, problem = load_config(tmp_path)
    assert cfg is None and "Not set up" in problem
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "555666")
    cfg, _ = load_config(tmp_path)
    assert cfg.chat_id == "555666"


def test_notepad_double_extension_is_found(tmp_path):
    (tmp_path / "telegram.txt.txt").write_text(GOOD, encoding="utf-8")
    assert load_config(tmp_path)[0] is not None


# ------------------------------------------------------------------ sending
def test_send_now_posts_html_message(tmp_path):
    http = FakeHTTP()
    tg(tmp_path, http, start=False).send_now("<b>hi</b>")
    p = http.posts[0]
    assert p["url"] == f"https://api.telegram.org/bot{TOKEN}/sendMessage" and p["timeout"] == notify.TIMEOUT
    assert p["json"] == {"chat_id": "987654321", "text": "<b>hi</b>", "parse_mode": "HTML",
                         "disable_web_page_preview": True}


@pytest.mark.parametrize("answer, message", [
    (Resp(400, {"ok": False, "description": "Bad Request: chat not found"}), "chat not found"),
    (Resp(502, ValueError("not json")), "HTTP 502"),
    (requests.ConnectionError(f"https://api.telegram.org/bot{TOKEN}/sendMessage"), "Network error: ConnectionError"),
])
def test_send_now_errors_never_show_the_token(tmp_path, answer, message):
    with pytest.raises(TelegramError) as exc:
        tg(tmp_path, FakeHTTP(answer), start=False).send_now("x")
    assert message in str(exc.value) and TOKEN not in str(exc.value)


def test_send_when_not_set_up(tmp_path):
    t_ = tg(tmp_path, text=None, start=False)
    assert not t_.enabled and t_.notify("x") is False
    with pytest.raises(TelegramError, match="Not set up"):
        t_.send_now("x")


def test_queue_delivers_and_retries(tmp_path):
    http = FakeHTTP(requests.Timeout("slow"), Resp(500, {"ok": False, "description": "Internal"}), Resp())
    t_ = tg(tmp_path, http)
    done = []
    assert t_.notify("hello", on_sent=lambda: done.append("sent"), on_dropped=lambda: done.append("dropped"))
    t_.wait_idle()
    assert done == ["sent"] and len(http.posts) == 3 and t_.status()["sent"] == 1
    assert t_.status()["last_error"] is None


def test_queue_gives_up_on_wrong_settings_and_stale_messages(tmp_path):
    http = FakeHTTP(Resp(401, {"ok": False, "description": "Unauthorized"}))
    t_ = tg(tmp_path, http)
    done = []
    t_.notify("a", on_dropped=lambda: done.append("a"))
    t_.notify("b", on_dropped=lambda: done.append("b"), created=time.time() - notify.MAX_AGE - 1)
    t_.wait_idle()
    assert done == ["a", "b"] and len(http.posts) == 1          # no retry after 401; stale never sent
    assert t_.status()["failed"] == 2 and "Unauthorized" in t_.status()["last_error"]


# ------------------------------------------------------------------ index trade alerts
class FakeNotifier:
    def __init__(self, enabled=True):
        self.enabled = enabled
        self.messages = []
        self.callbacks = []

    def notify(self, text, on_sent=None, on_dropped=None, created=None):
        if not self.enabled:
            return False
        self.messages.append(text)
        self.callbacks.append((on_sent, on_dropped, created))
        return True


def with_notifier(tr, n):
    tr.notifier = n
    return tr


def test_alert_text():
    e = {"key": "nifty", "side": "H5", "t": int(t(WED, 10, 55).timestamp()), "close": 25878.75,
         "level": 25858.84, "past10": True, "live": True}
    text = it.alert_text(e, "NIFTY 50", WED)
    assert text.splitlines() == ["🟢 <b>NIFTY 50 crossed above Day H5</b>", "Candle 10:55–11:00 · Wed 02 Dec",
                                 "Close <b>25,878.75</b> · H5 25,858.84 (+19.91)", "Also closed above H10"]
    late = it.alert_text({**e, "side": "L5", "close": 25600.0, "level": 25629.65, "past10": False,
                          "live": False, "found_at": t(WED, 11, 4).isoformat()}, "BANK NIFTY", WED)
    assert late.startswith("🔴 <b>BANK NIFTY crossed below Day L5</b>") and "(-29.65)" in late
    assert "Found late at 11:04" in late


def test_live_capture_sends_one_alert_and_records_it(tmp_path):
    tr, m = trader(tmp_path, t(WED, 9, 30, 8))
    n = with_notifier(tr, FakeNotifier()).notifier
    m.closes[NIFTY] = [26020, 26080, 26120, 26130]
    m.closes[BANK] = [60000] * 4
    tr.run_once()
    assert len(n.messages) == 1 and "NIFTY 50 crossed above Day H5" in n.messages[0]
    assert "Close <b>26,120.00</b>" in n.messages[0]
    on_sent, _, created = n.callbacks[0]
    assert created == int(t(WED, 9, 30).timestamp())             # age measured from the candle close
    tr.run_once()
    assert len(n.messages) == 1                                   # still queued: not sent twice
    on_sent()
    saved = json.loads((tmp_path / "index_trades" / "2026-12-02.json").read_text(encoding="utf-8"))
    assert saved["events"][0]["alert"] == "sent"
    run_again = trader(tmp_path, t(WED, 9, 35, 8))[0]
    with_notifier(run_again, n).run_once()
    assert len(n.messages) == 1                                   # restart: already sent, not repeated
    assert tr.snapshot()["today"]["rows"][0]["alert"] == "sent"


def test_unsent_alert_is_retried_after_restart(tmp_path):
    tr, m = trader(tmp_path, t(WED, 9, 30, 8))
    with_notifier(tr, FakeNotifier())
    m.closes[NIFTY] = [26020, 26080, 26120, 26130]
    m.closes[BANK] = [60000] * 4
    tr.run_once()                                                 # queued, then the app stops
    tr2, m2 = trader(tmp_path, t(WED, 9, 35, 8))
    n2 = with_notifier(tr2, FakeNotifier()).notifier
    m2.closes = {NIFTY: [26020, 26080, 26120, 26130, 26140], BANK: [60000] * 5}
    tr2.run_once()
    assert len(n2.messages) == 1 and "26,120.00" in n2.messages[0]


def test_failed_alert_is_recorded(tmp_path):
    tr, m = trader(tmp_path, t(WED, 9, 30, 8))
    n = with_notifier(tr, FakeNotifier()).notifier
    m.closes[NIFTY] = [26020, 26080, 26120, 26130]
    m.closes[BANK] = [60000] * 4
    tr.run_once()
    n.callbacks[0][1]()                                           # dropped
    assert tr.day["events"][0]["alert"] == "failed"
    tr.run_once()
    assert len(n.messages) == 1                                   # not retried forever


def test_old_crossings_found_after_restart_are_not_alerted(tmp_path):
    tr, m = trader(tmp_path, t(WED, 11, 0, 3))
    n = with_notifier(tr, FakeNotifier()).notifier
    m.closes[NIFTY] = [26020, 26080, 26120] + [26130] * 30 + [26050, 26110]   # 09:25 and 12:05 crossings
    m.closes[BANK] = [60000] * 35
    tr.run_once()
    assert n.messages == [] and tr.day["events"][0]["alert"] == "too_old"
    tr._now.now = t(WED, 12, 14, 3)                               # 12:05-12:10 found 4 min after it closed
    tr.run_once()
    assert len(n.messages) == 1 and "Candle 12:05–12:10" in n.messages[0] and "Found late at 12:14" in n.messages[0]


def test_alerts_off_when_not_set_up(tmp_path):
    tr, m = trader(tmp_path, t(WED, 9, 30, 8))
    n = with_notifier(tr, FakeNotifier(enabled=False)).notifier
    m.closes[NIFTY] = [26020, 26080, 26120, 26130]
    m.closes[BANK] = [60000] * 4
    tr.run_once()
    assert n.messages == [] and tr.day["events"][0]["alert"] == "off"


def test_end_to_end_with_real_sender(tmp_path):
    http = FakeHTTP()
    (tmp_path / "telegram.txt").write_text(GOOD, encoding="utf-8")
    # The sender shares the market clock: 1 s after the 09:30 check (independent of today's date).
    sender = Telegram(tmp_path, session=http, clock=lambda: t(WED, 9, 30, 9).timestamp())
    tr, m = trader(tmp_path, t(WED, 9, 30, 8))
    tr.notifier = sender
    m.closes[NIFTY] = [26020, 26080, 26120, 26130]
    m.closes[BANK] = [60000, 59650, 59600, 59650]
    tr.run_once()
    sender.wait_idle()
    texts = [p["json"]["text"] for p in http.posts]
    assert len(texts) == 2 and any("BANK NIFTY crossed below Day L5" in x for x in texts)
    assert all(e["alert"] == "sent" for e in tr.day["events"])


def test_sender_drops_alerts_older_than_15_minutes_by_its_clock(tmp_path):
    http = FakeHTTP()
    (tmp_path / "telegram.txt").write_text(GOOD, encoding="utf-8")
    now = t(WED, 12, 0).timestamp()
    sender = Telegram(tmp_path, session=http, clock=lambda: now)
    done = []
    sender.notify("fresh", on_sent=lambda: done.append("fresh"), created=now - 14 * 60)
    sender.notify("stale", on_dropped=lambda: done.append("stale dropped"), created=now - 16 * 60)
    sender.wait_idle()
    assert done == ["fresh", "stale dropped"] and [p["json"]["text"] for p in http.posts] == ["fresh"]


# ------------------------------------------------------------------ page
def test_page_shows_alert_status_and_test_button(tmp_path):
    sender = tg(tmp_path, FakeHTTP(), start=False)
    c = client(FakeService(), tmp_path, telegram=sender)
    html = c.get("/intraday/index-trade").get_data(as_text=True)
    assert "Telegram alerts on" in html and "chat …4321" in html and "Send test alert" in html
    assert TOKEN not in html and TOKEN not in json.dumps(c.get("/api/intraday/index-trade").get_json())


def test_test_button_sends_and_reports(tmp_path):
    http = FakeHTTP(Resp(), Resp(400, {"ok": False, "description": "Bad Request: chat not found"}))
    sender = tg(tmp_path, http, start=False)
    c = client(FakeService(), tmp_path, telegram=sender)
    r = c.post("/telegram/test")
    assert r.status_code == 303 and "telegram_test=ok" in r.headers["Location"]
    assert "test alert" in http.posts[0]["json"]["text"]
    assert "Test alert sent" in c.get(r.headers["Location"]).get_data(as_text=True)
    r = c.post("/telegram/test")
    page = c.get(r.headers["Location"]).get_data(as_text=True)
    assert "Test failed: Telegram: Bad Request: chat not found" in page


def test_test_button_picks_up_new_settings_without_restart(tmp_path):
    sender = tg(tmp_path, FakeHTTP(), text=None, start=False)
    c = client(FakeService(), tmp_path, telegram=sender)
    assert "Telegram alerts off" in c.get("/intraday/index-trade").get_data(as_text=True)
    (tmp_path / "telegram.txt").write_text(GOOD, encoding="utf-8")
    r = c.post("/telegram/test")
    assert "telegram_test=ok" in r.headers["Location"] and sender.enabled


def test_test_button_rejects_other_sites(tmp_path):
    c = client(FakeService(), tmp_path, telegram=tg(tmp_path, FakeHTTP(), start=False))
    assert c.post("/telegram/test", headers={"Origin": "http://evil.example"}).status_code == 403
