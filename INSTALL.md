# Installing Trade Web

How to install, configure, run, upgrade and remove a Trade Web release package
(`TradeWeb-<version>.zip`). For what the app does, see [README.md](README.md); for how it is built,
see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Requirements

| | |
|---|---|
| OS | Windows 10 or 11 (macOS/Linux work with the `.sh` scripts) |
| Python | 3.11 or newer from [python.org](https://www.python.org/downloads/) — tick **Add python.exe to PATH**. Tested on 3.13.2. |
| Internet | To install packages once, and to reach Fyers, NSE and (optionally) Telegram |
| Fyers | An API app at [myapi.fyers.in](https://myapi.fyers.in/dashboard) and **External 2FA TOTP** enabled on your account |
| Telegram | Optional — a bot from @BotFather for Index intraday trade alerts |
| Disk | ~250 MB including the Python packages |

The app listens on `127.0.0.1` only; nothing is exposed to your network.

## 1. Check the download

The package comes with `TradeWeb-<version>.zip.sha256`. In PowerShell, in the download folder:

```powershell
(Get-FileHash .\TradeWeb-1.0.0.zip -Algorithm SHA256).Hash.ToLower()
Get-Content .\TradeWeb-1.0.0.zip.sha256
```

The two values must match.

## 2. Install

1. Extract the zip to a permanent folder, e.g. `C:\TradeWeb\TradeWeb-1.0.0`.
   (Right-click → *Extract All*. Don't run it from inside the zip.)
2. Double-click **`setup_env.bat`**. It creates `.venv` and installs the exact package versions the
   release was tested with (`requirements.lock.txt`). Takes a few minutes the first time.

## 3. Configure

1. Copy **`fyersLogin.example.txt`** to **`fyersLogin.txt`** in the same folder and fill in your own
   values (`fy_id`, `app_id`, `secret_key`, `redirect_uri`, `totp_key`, `pin`). The example file
   explains where each one comes from.
2. Optional — Telegram alerts: copy **`telegram.example.txt`** to **`telegram.txt`** and fill in
   `bot_token` and `chat_id` (README → *Telegram alerts* has the step-by-step).
3. Optional settings (environment variables): `FYERS_PLAN=prime` for the Prime plan's higher API
   limits; `PORT` to use another port. All settings are listed in
   [docs/ARCHITECTURE.md §8](docs/ARCHITECTURE.md#8-configuration).

Never share or e-mail `fyersLogin.txt` or `telegram.txt`.

## 4. Verify

Double-click **`check.bat`**. It checks Python, the packages, `fyersLogin.txt`, the TOTP code, the
connection to Fyers and a full login, and says exactly which step fails.

## 5. Run

Double-click **`run.bat`**, or from a terminal in the folder:

```
run.bat                  # or: python run.py
run.bat --port 5001      # another port
run.bat --no-browser     # don't open the browser
```

The dashboard opens at `http://127.0.0.1:5000`. Keep the window open; **Ctrl+C** stops the app.
`http://127.0.0.1:5000/health` shows the running version:

```json
{"status": "ok", "version": "1.0.0", "fyers_connected": true, "token_created_at": "02 Dec 2026, 09:05 AM"}
```

**Keep it running during market hours.** Start it before **09:20 IST** on trading days: the scanners
start at 09:20, the History captures happen at 10:30 (day one) and 14:30 (expiry day), and alerts are
only sent while it runs. Crossings and prices missed while it was off are filled in where possible,
but option-writer strikes can't be reconstructed afterwards.

### Start automatically when you log in (optional)

1. Press **Win + R**, type `shell:startup`, press Enter.
2. Right-click in that folder → *New → Shortcut* → browse to `run.bat` in your install folder →
   *Next* → name it *Trade Web* → *Finish*.
3. Optional: right-click the shortcut → *Properties* → *Run: Minimized*.

The PC must be on and you must be logged in for the app to run.

## 6. Upgrade to a new version

Install the new version side by side, so you can go back if needed:

1. Stop the running app (Ctrl+C in its window).
2. Extract the new zip to a new folder, e.g. `C:\TradeWeb\TradeWeb-1.1.0`.
3. Copy these from the old folder into the new one:
   - `fyersLogin.txt` and `telegram.txt` (if used)
   - the whole **`data`** folder — it holds your History and Index trade records, which can't be
     re-created
4. In the new folder: run `setup_env.bat`, then `check.bat`, then `run.bat`.
5. Update the startup shortcut (if you made one) to the new `run.bat`.
6. Check `http://127.0.0.1:5000/health` shows the new version.

### Roll back

Stop the new version and start `run.bat` in the old folder. If the new version has already written
new records, copy its `data` folder back first so they aren't lost (older versions skip record
formats they don't recognise rather than failing).

## 7. Back up

Back up these from the install folder regularly:

| What | Why |
|---|---|
| `data\history\` | Nifty Weekly and Bank Nifty Expiry records — Fyers can't provide past open interest, so they can't be rebuilt |
| `data\index_trades\` | Every index H5/L5 capture |
| `data\swing\`, `data\scans\` | Past Swing and stock scan results (convenience) |
| `fyersLogin.txt`, `telegram.txt` | Keep a private copy somewhere safe |

Everything else in `data\` (cached candles, NSE lists, API usage, today's token) is rebuilt
automatically.

## 8. Uninstall

1. Stop the app and delete the startup shortcut if you made one.
2. Back up `data\` if you want to keep your records.
3. Delete the install folder. Nothing is installed outside it.

## Troubleshooting

| Symptom | What to do |
|---|---|
| `setup_env.bat`: *Python 3.11 or newer was not found* | Install Python from python.org with *Add python.exe to PATH*, open a new window, run it again |
| *Port 5000 is already in use* | Trade Web is already running — open `http://127.0.0.1:5000` — or use `run.bat --port 5001` |
| Page says *Couldn't connect to Fyers* | Run `check.bat`; it names the failing step (wrong PIN/TOTP, app_id, redirect_uri, secret). After fixing, click **Try again** |
| Stocks/indices show *Waiting for Fyers rate limit* | Normal near the start of the day while daily ranges load within Fyers' limits |
| *Send test alert* fails | The message on the page is Telegram's reason, e.g. *chat not found* (message your bot first / check `chat_id`) or *Unauthorized* (check `bot_token`) |
| Anything else | `logs\app.log` has the details; error pages show a reference code to search for in it |

## What's in the package

| Path | Contents |
|---|---|
| `app\` | The application (Python, templates, CSS, JavaScript, bundled Nifty 200 list) |
| `run.bat`, `run.py`, `run.sh` | Start the app |
| `setup_env.bat`, `setup_env.sh` | Create `.venv` and install packages |
| `check.bat`, `check_setup.py`, `check.sh` | Setup and login check |
| `requirements.lock.txt`, `requirements-dev.lock.txt` | Exact tested package versions |
| `requirements.txt`, `requirements-dev.txt` | Version ranges (for development) |
| `fyersLogin.example.txt`, `telegram.example.txt` | Settings templates |
| `docs\` | Architecture and API reference |
| `tests\` | Automated tests — `.venv\Scripts\python -m pytest` |
| `BUILD_INFO.json` | Version, build date, test result and a SHA-256 for every file |
| `data\`, `logs\` | Empty; filled at run time |
