"""Telegram alerts.

Settings come from telegram.txt next to run.py (git-ignored), or from the environment
variables TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID, which take precedence:

    bot_token = 123456789:AAH...      (from @BotFather)
    chat_id   = 987654321             (your chat with the bot; a group id starts with -)

Messages go out from a background thread, so a slow or unreachable Telegram never
holds up the scanners. Failed messages are retried with back-off; messages older
than MAX_AGE are dropped instead of being delivered late. The bot token is never
logged or shown on a page.
"""

from __future__ import annotations

import logging
import os
import queue
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import requests

log = logging.getLogger(__name__)

API = "https://api.telegram.org/bot{token}/{method}"
TIMEOUT = 10
MAX_AGE = 15 * 60          # seconds; an alert is useless after this
RETRY_DELAYS = (5, 15, 30, 60, 120, 240)
_TOKEN = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
_CHAT = re.compile(r"^-?\d{3,}$|^@[A-Za-z0-9_]{5,}$")
FILE_NAMES = ("telegram.txt", "telegram.txt.txt")


class TelegramError(Exception):
    pass


@dataclass(frozen=True)
class TelegramConfig:
    token: str
    chat_id: str

    @property
    def chat_hint(self) -> str:
        return "…" + self.chat_id[-4:] if len(self.chat_id) > 4 else self.chat_id


def _parse(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "//", ";")):
            continue
        m = re.match(r"^\s*([A-Za-z_][\w .-]*?)\s*[=:]\s*(.*)$", line)
        if not m:
            continue
        key = re.sub(r"[^a-z]", "", m.group(1).lower())
        value = m.group(2).strip().strip("'\"").strip()
        if "token" in key:
            values.setdefault("token", value)
        elif "chat" in key or key in {"id", "userid", "groupid"}:
            values.setdefault("chat_id", value)
    return values


def load_config(base_dir: Path) -> tuple[TelegramConfig | None, str]:
    """(config, problem). ``problem`` explains why alerts are off when config is None."""
    values: dict[str, str] = {}
    for name in FILE_NAMES:
        p = base_dir / name
        if p.is_file():
            try:
                values = _parse(p.read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeDecodeError) as exc:
                return None, f"Couldn't read {name}: {exc}"
            break
    token = os.environ.get("TELEGRAM_BOT_TOKEN") or values.get("token", "")
    chat = os.environ.get("TELEGRAM_CHAT_ID") or values.get("chat_id", "")
    if not token and not chat:
        return None, "Not set up - add telegram.txt (see README)"
    if not _TOKEN.match(token):
        return None, "telegram.txt: bot_token is missing or doesn't look like a BotFather token"
    if not _CHAT.match(chat):
        return None, "telegram.txt: chat_id is missing or isn't a number"
    return TelegramConfig(token, chat), ""


class Telegram:
    def __init__(self, base_dir: Path, *, session: requests.Session | None = None, start: bool = True,
                 clock=time.time):
        self.base_dir = base_dir
        self._clock = clock                      # epoch seconds; injectable for tests
        self.config, self.problem = load_config(base_dir)
        self._http = session or requests.Session()
        self._queue: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self.sent = 0
        self.failed = 0
        self.last_error: str | None = None
        self._thread: threading.Thread | None = None
        if start:
            self.start()

    @property
    def enabled(self) -> bool:
        return self.config is not None

    def reload(self) -> None:
        self.config, self.problem = load_config(self.base_dir)

    # ------------------------------------------------------------ sending
    def send_now(self, text: str) -> None:
        """Send one message and wait for Telegram's answer (raises TelegramError)."""
        cfg = self.config
        if cfg is None:
            raise TelegramError(self.problem)
        try:
            resp = self._http.post(API.format(token=cfg.token, method="sendMessage"),
                                   json={"chat_id": cfg.chat_id, "text": text, "parse_mode": "HTML",
                                         "disable_web_page_preview": True}, timeout=TIMEOUT)
        except requests.RequestException as exc:
            raise TelegramError(f"Network error: {type(exc).__name__}") from exc
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if resp.status_code != 200 or not data.get("ok"):
            desc = data.get("description") or f"HTTP {resp.status_code}"
            raise TelegramError(f"Telegram: {desc}")

    def notify(self, text: str, on_sent=None, on_dropped=None, created: float | None = None) -> bool:
        """Queue a message. ``created`` (epoch seconds, default now) is when the news happened:
        the message is dropped once it's older than MAX_AGE. Returns False when alerts aren't set up."""
        if not self.enabled:
            return False
        self._queue.put((created or self._clock(), text, on_sent, on_dropped))
        return True

    def _deliver(self, created: float, text: str, on_sent, on_dropped) -> None:
        for delay in (0, *RETRY_DELAYS):
            if delay:
                time.sleep(delay)
            if self._clock() - created > MAX_AGE:
                break
            try:
                self.send_now(text)
            except TelegramError as exc:
                with self._lock:
                    self.last_error = str(exc)
                log.warning("Telegram alert not sent (%s)%s", exc, "" if delay else " - retrying")
                if "chat not found" in str(exc).lower() or "unauthorized" in str(exc).lower():
                    break         # settings are wrong: retrying won't help
                continue
            with self._lock:
                self.sent += 1
                self.last_error = None
            if on_sent:
                on_sent()
            return
        with self._lock:
            self.failed += 1
        log.warning("Telegram alert dropped: %s", text.splitlines()[0])
        if on_dropped:
            on_dropped()

    def _loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self._queue.task_done()
                return
            try:
                self._deliver(*item)
            except Exception:  # never let the sender thread die
                log.exception("Telegram sender failed")
            finally:
                self._queue.task_done()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="telegram", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._queue.put(None)

    def wait_idle(self, timeout: float = 5.0) -> None:
        """Tests: wait until queued messages are handled."""
        end = time.time() + timeout
        while self._queue.unfinished_tasks > 0 and time.time() < end:
            time.sleep(0.01)

    def status(self) -> dict:
        with self._lock:
            return {"enabled": self.enabled, "problem": self.problem,
                    "chat": self.config.chat_hint if self.config else None,
                    "sent": self.sent, "failed": self.failed, "last_error": self.last_error}
