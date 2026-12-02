"""Checks the Trade_web setup step by step and says exactly what is wrong.

Run:  check.bat   (or:  .venv\\Scripts\\python check_setup.py)
Secrets are never printed in full.
"""

from __future__ import annotations

import importlib
import platform
import sys
import traceback
from pathlib import Path

BASE = Path(__file__).resolve().parent
OK, FAIL, WARN = "[ OK ]", "[FAIL]", "[WARN]"


def mask(v: str, keep: int = 3) -> str:
    return "*" * max(len(v) - keep, 0) + v[-keep:] if v else "(empty)"


def main() -> int:
    print(f"\nTrade_web setup check  -  folder: {BASE}\n")

    # 1. Python
    v = sys.version_info
    print(f"{OK if v >= (3, 11) else FAIL} Python {platform.python_version()} at {sys.executable}")
    if v < (3, 11):
        print("       Install Python 3.11+ from python.org, delete the .venv folder, run setup_env.bat again.")
        return 1
    if ".venv" not in sys.executable:
        print(f"{WARN} Not running from the project's .venv - run setup_env.bat, then check.bat.")

    # 2. Packages
    missing = []
    for mod in ("flask", "waitress", "pyotp", "requests", "fyers_apiv3.fyersModel"):
        try:
            importlib.import_module(mod)
        except Exception as exc:  # noqa: BLE001
            missing.append(f"{mod} ({type(exc).__name__}: {exc})")
    if missing:
        print(f"{FAIL} Packages not importable:\n       " + "\n       ".join(missing))
        print("       Run setup_env.bat again and read the first red error it prints.")
        return 1
    print(f"{OK} Packages installed (flask, waitress, pyotp, requests, fyers-apiv3)")

    # 3. Credentials file
    from app.config import CredentialsError, find_credentials_file, load_credentials

    try:
        path = find_credentials_file(BASE)
        print(f"{OK} Found credentials file: {path}")
        if path.name.lower() != "fyerslogin.txt":
            print(f"{WARN} File is named '{path.name}' - it works, but you may want to rename it to fyersLogin.txt")
        creds = load_credentials(path)
    except CredentialsError as exc:
        print(f"{FAIL} {exc}")
        return 1
    print(f"{OK} Credentials parsed:")
    print(f"       fy_id        = {creds.fy_id}")
    print(f"       app_id       = {creds.app_id}")
    print(f"       secret_key   = {mask(creds.secret_key)}")
    print(f"       redirect_uri = {creds.redirect_uri}")
    print(f"       totp_key     = {mask(creds.totp_key)}  ({len(creds.totp_key)} chars)")
    print(f"       pin          = {'*' * len(creds.pin)}  ({len(creds.pin)} digits)")
    if not creds.pin.isdigit():
        print(f"{WARN} pin should be digits only.")

    # 4. TOTP
    import pyotp

    try:
        code = pyotp.TOTP(creds.totp_key).now()
        print(f"{OK} TOTP generated: {code}  <- should match the code in your authenticator app right now")
    except Exception as exc:  # noqa: BLE001
        print(f"{FAIL} totp_key is not a valid TOTP secret: {exc}")
        print("       Use the long key shown when enabling External 2FA TOTP in Fyers, not a 6-digit code.")
        return 1

    # 5. Network
    import requests

    try:
        requests.get("https://api-t1.fyers.in", timeout=10)
        print(f"{OK} Can reach Fyers servers")
    except requests.RequestException as exc:
        print(f"{FAIL} Cannot reach Fyers (internet / firewall / proxy?): {exc}")
        return 1

    # 6. Full login + profile
    from app.fyers_service import FyersAuthError, FyersService

    svc = FyersService(BASE, BASE / "data", BASE / "logs")
    try:
        svc.clear_token()
        svc.get_model(force_login=True)
        print(f"{OK} Fyers TOTP login succeeded - access token saved in data/access_token.json")
    except FyersAuthError as exc:
        print(f"{FAIL} Fyers login failed at step -> {exc}")
        return 1
    except Exception:  # noqa: BLE001
        print(f"{FAIL} Unexpected error during login:")
        traceback.print_exc()
        return 1

    prof = svc.profile()
    if prof.get("s") == "ok":
        print(f"{OK} Profile: {prof['data'].get('name')} ({prof['data'].get('fy_id')})")
    else:
        print(f"{FAIL} Profile call returned: {prof}")
        return 1
    funds = svc.funds()
    print(f"{OK if funds.get('s') == 'ok' else FAIL} Funds call: {funds.get('s')} {funds.get('message', '')}")

    print("\nAll checks passed. Start the dashboard with run.bat\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
