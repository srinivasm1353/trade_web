"""Reads Fyers credentials from fyersLogin.txt.

Accepts many layouts: ``key = value`` / ``key: value`` lines, JSON, a Python
dict, .env style (``FYERS_TOTP_KEY=...``), or plain values one per line.
Key names are matched loosely (``totp_key``, ``TOTP KEY``, ``FYERS_TOTP_KEY``...),
and unlabelled values are recognised by their shape.

Required values:
    fy_id         Your Fyers client ID used to log in (e.g. XA12345)
    app_id        API app ID from myapi.fyers.in, including the suffix (e.g. ABCD1234-100)
    secret_key    API app secret
    redirect_uri  Redirect URL registered on the API app
    totp_key      The TOTP secret shown when you enabled external 2FA
    pin           Your 4-digit Fyers login PIN
"""

from __future__ import annotations

import ast
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

FIELDS = ("fy_id", "app_id", "secret_key", "redirect_uri", "totp_key", "pin")

_APP_ID_PATTERN = re.compile(r"^[A-Z0-9]+-\d+$", re.IGNORECASE)
_FY_ID_PATTERN = re.compile(r"^[A-Z]{1,3}\d{4,6}$", re.IGNORECASE)
_BASE32_PATTERN = re.compile(r"^[A-Z2-7]{16,}=*$", re.IGNORECASE)

EXAMPLE = """fy_id = XA12345
app_id = ABCD1234EF-100
secret_key = YOURSECRET
redirect_uri = https://trade.fyers.in/api-login/redirect-uri/index.html
totp_key = ABCDEFGHIJKLMNOPQRSTUVWXYZ234567
pin = 1234"""


class CredentialsError(Exception):
    """Raised when fyersLogin.txt is missing or incomplete."""


@dataclass(frozen=True)
class FyersCredentials:
    fy_id: str
    app_id: str
    secret_key: str
    redirect_uri: str
    totp_key: str
    pin: str

    @property
    def app_id_short(self) -> str:
        return self.app_id.rsplit("-", 1)[0]

    @property
    def app_type(self) -> str:
        return self.app_id.rsplit("-", 1)[1]


def _normalise(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


def _field_for_key(key: str, value: str) -> str | None:
    """Map a key name (any style: totp_key, FYERS_TOTP_KEY, TotpSecret...) to a field."""
    k = _normalise(key)
    if not k:
        return None
    if "totp" in k or k in {"2fakey", "otpkey", "otpsecret", "authenticatorkey"}:
        return "totp_key"
    if "redirect" in k or "callback" in k:
        return "redirect_uri"
    if "secret" in k:
        return "secret_key"
    if "apptype" in k:
        return "app_type"
    if any(t in k for t in ("appid", "apiid", "apikey", "appkey")):
        return "app_id"
    if "clientid" in k or k in {"client", "fyersclient"}:
        # Fyers calls both the login ID and the API app ID a "client id".
        return "app_id" if _APP_ID_PATTERN.match(value) else "fy_id"
    if any(t in k for t in ("fyid", "fyersid", "userid", "username", "loginid", "clientcode", "accountid")) \
            or k in {"user", "login", "id", "ucc"}:
        return "fy_id"
    if "pin" in k and "change" not in k:
        return "pin"
    return None


def _guess_field(value: str) -> str | None:
    """Recognise an unlabelled value by its shape."""
    if value.lower().startswith(("http://", "https://")):
        return "redirect_uri"
    if _APP_ID_PATTERN.match(value):
        return "app_id"
    if re.fullmatch(r"\d{4,6}", value):
        return "pin"
    if _FY_ID_PATTERN.match(value):
        return "fy_id"
    if len(value.replace(" ", "")) >= 26 and _BASE32_PATTERN.match(value.replace(" ", "")):
        return "totp_key"
    if re.fullmatch(r"[A-Za-z0-9]{8,14}", value):
        return "secret_key"
    return None


def _clean(value) -> str:
    v = str(value).strip()
    quoted = re.match(r"""^(["'])(.*?)\1""", v)
    if quoted:  # "value"  # trailing comment
        return quoted.group(2).strip()
    v = re.split(r"\s+#", v, maxsplit=1)[0]  # value  # trailing comment
    return v.strip().rstrip(",;").strip().strip("'\"").strip()


def _flatten(obj, out: list[tuple[str, str]]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                _flatten(v, out)
            else:
                out.append((str(k), _clean(v)))
    elif isinstance(obj, list):
        for v in obj:
            _flatten(v, out)


def _pairs(text: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Return (key, value) pairs and unlabelled values from the file text."""
    stripped = text.strip()
    # JSON or a Python dict, e.g. {"fy_id": "XA12345", ...}
    if stripped.startswith("{") or stripped.startswith("["):
        for loader in (json.loads, ast.literal_eval):
            try:
                pairs: list[tuple[str, str]] = []
                _flatten(loader(stripped), pairs)
                return pairs, []
            except (ValueError, SyntaxError, TypeError):
                continue

    pairs, loose = [], []
    for raw in text.splitlines():
        line = raw.strip().strip("{}[]").strip()
        if not line or line.startswith(("#", "//", ";")):
            continue
        line = re.sub(r"^(export|set)\s+", "", line, flags=re.IGNORECASE)
        # Split "a=1, b=2" style lines into parts, but never inside a URL.
        parts = re.split(r"[,;]\s*(?=[A-Za-z_][\w .-]*\s*[=:])", line)
        for part in parts:
            m = re.match(r"^\s*([A-Za-z_\"'][\w .\"'-]*?)\s*(?:=|:(?!//))\s*(.*)$", part)
            if m and not part.lower().lstrip().startswith(("http://", "https://")):
                pairs.append((m.group(1).strip("'\" "), _clean(m.group(2))))
            elif _clean(part):
                loose.append(_clean(part))
    return pairs, loose


def parse_credentials(text: str) -> FyersCredentials:
    pairs, loose = _pairs(text)
    values: dict[str, str] = {}
    unknown_keys: list[str] = []

    for key, value in pairs:
        field = _field_for_key(key, value)
        if field and value and field not in values:
            values[field] = value
        elif not field:
            unknown_keys.append(key)
            if value:
                loose.append(value)

    # Values without a recognised label: identify them by their shape.
    for value in loose:
        field = _guess_field(value)
        if field and field not in values:
            values[field] = value

    # app_id written without its "-100" suffix (optionally with a separate app_type)
    app_type = values.pop("app_type", None)
    if "app_id" in values and not _APP_ID_PATTERN.match(values["app_id"]):
        values["app_id"] = f"{values['app_id']}-{app_type or '100'}"

    missing = [f for f in FIELDS if f not in values]
    if missing:
        seen = ", ".join(k for k, _ in pairs) or "none"
        raise CredentialsError(
            "fyersLogin.txt is missing: " + ", ".join(missing) + ".\n"
            f"Key names found in your file: {seen}\n"
            f"Unrecognised keys: {', '.join(unknown_keys) or 'none'}\n\n"
            "Expected lines like:\n" + EXAMPLE
        )

    values["totp_key"] = values["totp_key"].replace(" ", "").upper()
    values["fy_id"] = values["fy_id"].upper()
    values["app_id"] = values["app_id"].upper()
    if not _APP_ID_PATTERN.match(values["app_id"]):
        raise CredentialsError(
            f"app_id should look like ABCD1234EF-100 (app ID plus suffix), got '{values['app_id']}'."
        )
    return FyersCredentials(**{f: values[f] for f in FIELDS})


CREDENTIALS_NAMES = ("fyersLogin.txt", "fyersLogin.txt.txt", "fyersLogin")


def find_credentials_file(base_dir: Path) -> Path:
    """Locate fyersLogin.txt.

    Checked in order: the FYERS_LOGIN_FILE environment variable, the project
    folder, then its parent folder (covers a zip extracted into an extra
    Trade_web\\Trade_web level). Also accepts "fyersLogin.txt.txt", which
    Notepad creates when Windows hides file extensions.
    """
    env = os.environ.get("FYERS_LOGIN_FILE")
    if env:
        p = Path(env).expanduser()
        if p.is_file():
            return p
        raise CredentialsError(f"FYERS_LOGIN_FILE points to {p}, but that file doesn't exist.")

    for folder in (base_dir, base_dir.parent):
        for name in CREDENTIALS_NAMES:
            p = folder / name
            if p.is_file():
                return p
        # case-insensitive match (e.g. FyersLogin.TXT)
        if folder.is_dir():
            for p in folder.iterdir():
                if p.is_file() and p.name.lower() in {n.lower() for n in CREDENTIALS_NAMES}:
                    return p

    raise CredentialsError(
        f"fyersLogin.txt not found. Put it in {base_dir} (next to run.py), "
        "or set the FYERS_LOGIN_FILE environment variable to its full path."
    )


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):  # Notepad "Unicode" (UTF-16)
        return raw.decode("utf-16")
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def load_credentials(path: Path) -> FyersCredentials:
    if path.is_dir():
        path = find_credentials_file(path)
    if not path.exists():
        raise CredentialsError(f"Credentials file not found: {path}")
    return parse_credentials(_read_text(path))
