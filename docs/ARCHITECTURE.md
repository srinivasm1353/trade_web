# Trade Web — Architecture and Technology

Trade Web is a personal trading dashboard for a Fyers broker account. It runs on the user's own
Windows PC, serves a web UI on `http://127.0.0.1:5000`, and runs background jobs that scan the
NSE market through the Fyers API, record option-writer history, and send Telegram alerts.

- **API reference** (every endpoint with request and response): [API.md](API.md)
- **User guide** (what each page shows and why): [../README.md](../README.md)

---

## 1. Technology stack

| Layer | Technology | Version in use | Notes |
|---|---|---|---|
| Language | Python | 3.13.2 (3.11+ supported) | `pyproject.toml` targets py311 |
| Web framework | Flask | 3.1.3 | One app factory: `app.create_app()` |
| WSGI toolkit | Werkzeug | 3.1.9 | Used by Flask; dev server only with `--debug` |
| Templates | Jinja2 | 3.1.6 | Server-rendered HTML; `StrictUndefined` in tests |
| Production server | Waitress | 3.0.2 | Pure-Python WSGI server, 8 threads, bound to 127.0.0.1 |
| Broker SDK | fyers-apiv3 | 3.3.0 | Installed with `--no-deps` (its pins don't install on 3.13) |
| HTTP client | requests / urllib3 | 2.34.2 / 2.8.0 | Fyers login, Telegram, NSE downloads |
| 2FA | PyOTP | 2.12.1 | Generates the Fyers TOTP for unattended login |
| Data | pandas, numpy | 3.1.1, 2.5.5 | Installed for upcoming features; current code uses plain Python |
| Front end | HTML + CSS + vanilla JavaScript | — | No build step, no JS framework, no CDN |
| Tests | pytest | 9.2.0 | 245 tests, no network access |
| Lint / format | ruff | 0.17.6 | Rules E, F, I, B, UP; line length 120 |
| Alerts | Telegram Bot API | — | `sendMessage`, HTML parse mode |
| IDE | VS Code | — | `.vscode/` has the interpreter, F5 debug config, pytest and ruff settings |

External services:

| Service | Used for | Base URL |
|---|---|---|
| Fyers login (vagator) | TOTP login steps 1–3 | `https://api-t2.fyers.in/vagator/v2` |
| Fyers API v3 | token, profile, funds, holdings, positions | `https://api-t1.fyers.in/api/v3` |
| Fyers Data API | quotes, candles (history), option chain | `https://api-t1.fyers.in/data` |
| NSE archives | Nifty 200 / Nifty 500 constituent lists | `https://nsearchives.nseindia.com/content/indices/` |
| Telegram Bot API | alerts | `https://api.telegram.org/bot<token>/` |

---

## 2. Architecture

```mermaid
flowchart LR
  subgraph Browser["Browser (this PC)"]
    UI["Pages: Account · Intraday · Swing · History"]
    JS["intraday.js · scanner.js · index_trade.js · swing.js<br/>(poll JSON every 5–20 s)"]
  end

  subgraph App["Trade Web process (Waitress, 127.0.0.1:5000)"]
    Flask["Flask app<br/>routes · security guard · error pages"]
    VM["viewmodels.py<br/>clean Fyers payloads"]
    subgraph BG["Background threads (daemon)"]
      S["Scanner<br/>Nifty 200 Day H5/L5"]
      IT["IndexTrader<br/>NIFTY/BANKNIFTY H5/L5"]
      SW["SwingScanner<br/>Nifty 500 Month H5/L5"]
      NW["NiftyWeekly<br/>ExpiryHistory"]
      BN["BankNiftyMonthly<br/>ExpiryHistory"]
      TG["Telegram sender<br/>queue + retries"]
    end
    FS["FyersService<br/>login · token cache · retries"]
    RL["RateLimiter<br/>data + user budgets"]
  end

  Disk[("data/*.json<br/>logs/app.log")]
  Fyers[("Fyers API")]
  NSE[("NSE archives")]
  Tele[("Telegram")]

  UI --> Flask
  JS --> Flask
  Flask --> VM --> FS
  Flask -. snapshots .-> S & IT & SW & NW & BN
  S & IT & SW & NW & BN --> FS
  FS --> RL --> Fyers
  S & SW --> NSE
  IT --> TG --> Tele
  S & IT & SW & NW & BN & FS & RL --> Disk
```

Key design points:

- **One process, no database.** State lives in memory and is persisted as small JSON files in
  `data/`, written atomically (write `*.tmp`, then `os.replace`). Every job reloads its state on start.
- **Pages never call Fyers for the lists.** The background jobs do the scanning on a schedule; the
  pages and their JSON endpoints read the latest in-memory snapshot. Only the Account page, the index
  card and the open history series fetch live data, and those use short-lived caches.
- **Every Fyers call goes through one service** (`FyersService._call`) that applies rate limits,
  timeouts, retries, and one automatic re-login when the token expires.
- **Fyers data is cleaned before templates see it.** `viewmodels.py` turns raw payloads into dicts
  where every key exists, so a missing or renamed Fyers field shows as "-" instead of crashing a page.

---

## 3. Code layout

```
run.py                  Entry point / CLI (python run.py --help)
run.bat, run.sh         Launchers: create .venv if missing, install packages, start run.py
setup_env.bat/.sh       One-time setup of .venv
check.bat/.sh           Runs check_setup.py: Python, packages, credentials, TOTP, network, login
check_setup.py
build_package.py        Builds and verifies the release zip (dist/)
install_trade_web.py    Old self-extracting installer - outdated, not packaged
requirements.txt        Runtime packages;  requirements-dev.txt adds pytest + ruff
requirements.lock.txt   Exact tested runtime versions (+ requirements-dev.lock.txt for tools)
INSTALL.md              Install / upgrade / rollback guide shipped in the package
deploy/godaddy-vps/     Linux server deployment: install.sh, systemd service, nginx, fail2ban, DEPLOY.md
*.example.txt           Settings templates for fyersLogin.txt and telegram.txt
pyproject.toml          ruff + pytest configuration

app/
  __init__.py           create_app(): routes, security guard, error handlers, Jinja filters, logging
  config.py             Reads fyersLogin.txt (flexible formats) -> FyersCredentials
  fyers_service.py      TOTP login, token cache, FyersModel wrapper, quote/option-chain caches
  ratelimit.py          Sliding-window rate limiters with a persisted daily counter
  viewmodels.py         Raw Fyers payload -> page-ready dicts; highest-OI option writers
  universe.py           Nifty 200 / Nifty 500 lists from NSE (weekly), bundled fallback
  scanner.py            Intraday: Nifty 200 stocks crossing Day H5 / Day L5 (5-minute)
  index_trade.py        Intraday: NIFTY 50 / BANK NIFTY crossing Day H5 / Day L5 (5-minute)
  swing.py              Swing: Nifty 500 closing near Month-H5 / Month-L5
  history.py            History: highest PE/CE writer strikes per expiry (weekly + monthly cycles)
  notify.py             Telegram alerts (telegram.txt), background sender
  data/nifty200.csv     Bundled Nifty 200 list
  templates/            base, dashboard, intraday, _intraday_tabs, index_trade, swing,
                        expiry_history, error
  static/css/style.css  All styling (dark theme)
  static/js/            intraday.js, scanner.js, index_trade.js, swing.js
tests/                  pytest suite (fake Fyers, fake Telegram, fake clocks)
docs/                   This documentation
data/                   Runtime state (git-ignored)
logs/                   app.log (rotated) + Fyers SDK logs
```

---

## 4. Modules in detail

### 4.1 `run.py` — launcher
- Parses `--port`, `--no-browser`, `--debug`, `--threads` (env fallbacks `PORT`, `NO_BROWSER`,
  `FLASK_DEBUG`). There is deliberately no `--host` option.
- If started with a Python other than `.venv`'s, it re-launches itself with `.venv\Scripts\python.exe`
  (guard variable `TRADE_WEB_NO_RELAUNCH=1` prevents loops).
- Refuses to start if the port is already in use (exit code 1) and points at the running instance.
- Production: `waitress.serve(app, host="127.0.0.1", port, threads=8)`. Debug: Flask's reloader; the
  background jobs start only in the serving process (`WERKZEUG_RUN_MAIN`).

### 4.2 `app/__init__.py` — Flask application
- `create_app(service=None, *, strict_templates, log_dir, scanner, swing, nifty_weekly,
  banknifty_monthly, index_trader, telegram, start_background)` — every collaborator can be
  injected, which is how the tests run without network access.
- Registers Jinja filters: `inr` (₹ with Indian digit grouping), `points`, `oi` (Cr/L units),
  `strike`, `qty`, `pct`, `tone` (up/down CSS class), `mask`, `yesno`.
- Security guard and response headers: see [§7](#7-security).
- Error handling: `HTTPException` → JSON for `/api/*`, an HTML error page otherwise; any other
  exception → 500 with a short reference code that is also written to `logs/app.log`.

### 4.3 `config.py` — credentials
- Finds `fyersLogin.txt` via `FYERS_LOGIN_FILE`, the project folder, or its parent (also accepts
  Notepad's `fyersLogin.txt.txt`).
- Accepts `key = value`, `key: value`, `.env`, JSON, Python-dict and unlabelled layouts; recognises
  values by shape when unlabelled. Required: `fy_id, app_id, secret_key, redirect_uri, totp_key, pin`.

### 4.4 `fyers_service.py` — Fyers access
- **Login** (no browser): `send_login_otp_v2` → `verify_otp` (TOTP) → `verify_pin_v2` →
  `api/v3/token` (auth code) → `validate-authcode` (access token). Details in [API.md §3](API.md#3-outbound-fyers-api).
- **Token cache:** `data/access_token.json`, valid for the IST calendar day and the same `app_id`;
  verified with one `get_profile` call before reuse.
- **Failure handling:** after a failed login it waits 60 s before trying again on its own (protects
  the account from repeated wrong PIN/TOTP). Token-rejected codes `{-8, -15, -16, -17, -300, -352,
  401}` trigger one fresh login and one retry.
- **HTTP hardening:** 15 s timeout on every SDK request; `GET` retried twice on 502/503/504.
- **Caches:** `cached_quotes` and `cached_optionchain` reuse a good answer for `max_age` seconds and
  serve the last good answer (`"stale": true`) if a refresh fails.
- Batches quotes in groups of 50 (Fyers' maximum per call).

### 4.5 `ratelimit.py` — API budget
Fyers' Standard plan allows 5/s, 50/min, 5,000/day on the Data API and blocks the account for the day
after repeated per-minute breaches, so every call waits for a slot **before** it is sent.

| Plan (`FYERS_PLAN`) | Data API (per s / min / day) | User API (per s / min / day) |
|---|---|---|
| `standard` (default) | 4 / 40 / 4,500 | 8 / 150 / 90,000 |
| `prime` | 8 / 400 / 450,000 | 8 / 400 / 450,000 |

After a `-429` from Fyers all calls on that API pause for 65 s. The daily counter is stored in
`data/api_usage.json` so restarts don't reset it.

### 4.6 `scanner.py` — Nifty 200 Day H5 / Day L5
- Levels (Pine Script "Volume Candle with FII/DII data"): `H5 = day open + ADR(5)/2`,
  `L5 = day open − ADR(5)/2`, H10/L10 with ADR(10); ADR from completed daily candles.
- A stock is listed when the **latest completed 5-minute candle** crossed: closed beyond the level
  while the previous close was not (`ta.crossover` / `ta.crossunder`).
- Budget design: daily candles once a day (~200 calls, cached in `data/daily_candles.json`); each scan
  takes quotes for all 200 stocks (4 calls) and fetches 5-minute candles only where the quote can't
  settle the answer.
- The final 15:25–15:30 candle is judged only live at 15:30:08 (after the close Fyers' last candle
  carries NSE's official closing price).

### 4.7 `index_trade.py` — NIFTY 50 / BANK NIFTY crossings
- Same levels and crossing rule as the scanner, applied to `NSE:NIFTY50-INDEX` and
  `NSE:NIFTYBANK-INDEX`. Day open = open of the 09:15 candle (verified equal to Fyers' daily open).
- Every crossing of the day is recorded (not only the latest), with candle, close (captured price),
  level, H10/L10 flag, when it was found and whether that was live.
- Each run re-reads the whole day's candles, so crossings that happened while the app was off are
  still captured ("found HH:MM"). Captures are never removed.
- Hands new captures to the Telegram sender; tracks each alert as
  `pending → sent | failed`, or `off` / `too_old` (found > 15 min after its candle closed).

### 4.8 `swing.py` — Nifty 500 Month-H5 / Month-L5
- `Month-H5/L5 = month open ± AMR(5)/2`, AMR from the last 5 completed months (built from daily
  candles). Lists stocks whose daily close is within 0.5 % of either level.
- Monthly levels fetched once a month per stock (~500 calls, cached in `data/monthly_levels.json`);
  each evening needs 10 quote calls.

### 4.9 `history.py` — option-writer history per expiry
- `ExpiryHistory` with a `Cycle` strategy: `Weekly` (every Tuesday) for **Nifty Weekly** and
  `Monthly` (last Tuesday of the month) for **Bank Nifty Expiry**. A holiday moves the expiry to the
  previous trading day; the actual date always comes from the option chain.
- **Day one** = first trading day after the previous expiry, worked out from the index's real
  trading days.
- 10:30 IST on day one: strikes with the highest PE and CE open interest and their prices; the two
  contracts are then fixed. 14:30 IST on expiry day: prices of the same two contracts.
- Missed moments are back-filled from 1-minute candles where that stays truthful (prices), never for
  strikes; missed series are recorded as `missed`. The first series of an empty history is captured
  at the next 10:30 and marked `mid-series`.

### 4.10 `notify.py` — Telegram
- Settings from `telegram.txt` (`bot_token`, `chat_id`) or `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID`.
- `send_now()` is synchronous (used by the test button). `notify()` queues a message for the sender
  thread: retries after 5, 15, 30, 60, 120, 240 s; stops at once on `Unauthorized` / `chat not found`;
  drops messages older than 15 minutes.
- The token is never logged or rendered; errors report only Telegram's description or the exception
  type.

### 4.11 `universe.py` — stock lists
Downloads NSE's `ind_nifty200list.csv` / `ind_nifty500list.csv` at most weekly into `data/`, sanity
checks the row count before replacing the cached copy, and falls back to the last copy or the bundled
Nifty 200 list.

---

## 5. Background jobs and schedule (IST, Mon–Fri)

| Job (thread name) | When it runs | Fyers calls |
|---|---|---|
| Scanner (`h5l5-scanner`) | 08:55 (daily ranges), 09:20:08 then every 5 min + 8 s to 15:30:08, 15:36 | ~200/day for ranges, 4+ per scan |
| IndexTrader (`index-trade`) | 09:20:08 then every 5 min + 8 s to 15:30:08; also at start | 2 per run, +2 once a day |
| SwingScanner (`swing-scanner`) | 16:00, at start-up if the last run is missing, or *Run now* | 10/day, ~500 once a month |
| NiftyWeekly (`history-nifty-weekly`) | checks every 30 s; wakes exactly at 10:30 and 14:30 | ~2 at 10:30 daily, 1–3 on expiry |
| BankNiftyMonthly (`history-banknifty-monthly`) | same as above, monthly cycle | same |
| Telegram sender (`telegram`) | whenever a message is queued | — (Telegram API) |

All threads are daemon threads: Ctrl+C stops the server and the process exits cleanly. Exceptions
inside a job are logged and shown as the job's status; the job keeps running.

---

## 6. Data files

All under `data/` (git-ignored) unless noted. JSON files are written atomically.

| File | Written by | Contents |
|---|---|---|
| `access_token.json` | FyersService | `app_id`, `access_token`, `date`, `created_at` (today's token) |
| `api_usage.json` | RateLimiter | `{date, data: n, user: n}` calls used today |
| `daily_candles.json` | Scanner | Per stock: daily candles + `fetched_at` |
| `scans/YYYY-MM-DD.json` | Scanner | Session state: per-stock side tracking, latest lists, all crossings (version 3) |
| `nifty200.csv`, `nifty500.csv` | universe | NSE constituent lists (refreshed weekly) |
| `monthly_levels.json` | SwingScanner | Per stock: month, Month-H5/L5/H10/L10 |
| `swing/YYYY-MM-DD.json` | SwingScanner | Result of each evening run (version 1) |
| `index_daily.json` | IndexTrader | NIFTY/BANK NIFTY daily candles for ADR |
| `index_trades/YYYY-MM-DD.json` | IndexTrader | Levels, latest candle, every capture with alert state (version 1) |
| `history/nifty_weekly.json` | NiftyWeekly | One record per weekly expiry (version 2) |
| `history/banknifty_monthly.json` | BankNiftyMonthly | One record per monthly expiry (version 2) |
| `logs/app.log` | logging | App log, rotated at 1 MB, 5 files kept |
| `logs/fyersApi.log`, `logs/fyersRequests.log` | Fyers SDK | SDK logs |

Project-root secrets (git-ignored): `fyersLogin.txt`, `telegram.txt`.

History record (one expiry):

```json
{
  "expiry": "2026-12-01", "day_one": "2026-11-25", "status": "closed",
  "entry": {"at": "2026-11-30T10:34:44+05:30", "late": true, "mid_series": true,
            "source": "1-minute candles", "spot": 25835.1, "pcr": 0.74},
  "exit":  {"at": "2026-12-01T14:32:09+05:30", "late": true, "source": "1-minute candles", "spot": 25921.6},
  "pe": {"symbol": "NSE:NIFTY26D0125800PE", "strike": 25800.0, "oi": 17631185.0, "oich": 13005725.0,
         "edge": false, "entry": 91.65, "exit": 2.6},
  "ce": {"symbol": "NSE:NIFTY26D0126000CE", "strike": 26000.0, "oi": 23408645.0, "oich": 5648145.0,
         "edge": false, "entry": 55.05, "exit": 11.65},
  "notes": ["History started on Mon 30 Nov; this series began on Wed 25 Nov, ..."]
}
```

`status` is one of `open`, `closed`, `missed`, `exit_missed`.

Index trade capture (one event in `index_trades/<date>.json`):

```json
{"key": "nifty", "side": "H5", "t": 1796183700, "close": 26120.0, "level": 26100.0,
 "past10": false, "found_at": "2026-12-02T09:25:08+05:30", "live": true,
 "alert": "sent", "alert_at": "2026-12-02T09:25:09+05:30"}
```

`t` is the candle's start time (epoch seconds); `alert` is one of `off`, `pending`, `sent`, `failed`,
`too_old`.

---

## 7. Security

| Control | Where | What it does |
|---|---|---|
| Loopback only | `run.py` | Binds to `127.0.0.1`; no option to bind elsewhere |
| Host allow-list | `guard()` | `Host` must be `127.0.0.1`, `localhost` or a name in `TRADE_WEB_ALLOWED_HOSTS`, else 400 (blocks DNS rebinding) |
| Server deployment | `deploy/godaddy-vps/` | nginx in front: HTTPS, website login (bcrypt htpasswd + fail2ban), rate limit; the app stays on `127.0.0.1` as an unprivileged, sandboxed systemd service; secrets mode 640 root:tradeweb |
| CSRF guard | `guard()` | Non-GET requests need `Sec-Fetch-Site: same-origin`; browsers without it fall back to an `Origin`/`Referer` check that rejects other hosts and `null` |
| CSP | `after_request` | `default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; frame-ancestors 'none'; form-action 'self'` |
| Other headers | `after_request` | `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin` |
| No caching | `after_request` | `Cache-Control: no-store` on everything except static files |
| Secrets on disk | `.gitignore` | `fyersLogin.txt`, `telegram.txt`, `data/access_token.json` |
| Masking | templates, `check_setup.py`, `notify.py` | PAN/mobile masked on pages; Telegram token never logged or shown |
| Login lock-out protection | FyersService | 60 s cool-down after a failed login |

Note: `/api/profile` returns Fyers' raw profile, including unmasked PAN, e-mail and mobile number.
That is acceptable only because the server is reachable from this PC alone, or, on the VPS, only
after the website login.

---

## 8. Configuration

| Setting | Where | Default | Purpose |
|---|---|---|---|
| `fyersLogin.txt` | project root | — | Fyers credentials (required) |
| `FYERS_LOGIN_FILE` | env | — | Full path to the credentials file instead |
| `FYERS_PLAN` | env | `standard` | `prime` for the higher Fyers limits |
| `telegram.txt` | project root | — | `bot_token`, `chat_id` for alerts (optional) |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | env | — | Override `telegram.txt` |
| `PORT` / `--port` | env / CLI | 5000 | Listening port |
| `NO_BROWSER=1` / `--no-browser` | env / CLI | off | Don't open the browser |
| `FLASK_DEBUG=1` / `--debug` | env / CLI | off | Flask dev server with reload (VS Code F5 sets this) |
| `--threads` | CLI | 8 | Waitress worker threads |
| `TRADE_WEB_ALLOWED_HOSTS` | env | — | Extra comma-separated host names to answer (set only on the VPS, behind nginx) |

---

## 9. Logging and monitoring
- `logs/app.log`: INFO and above from the app; `urllib3`, `werkzeug` and `waitress.queue` are limited
  to WARNING. Format: `2026-12-02 09:25:08,123 INFO    app.index_trade: ...`.
- Every captured crossing, history capture, login, rate-limit pause and alert failure is logged.
- `GET /health` reports whether the Fyers session is connected (see [API.md](API.md#21-get-health)).
- The Intraday page shows today's Fyers data-call usage against the daily budget.

---

## 10. Development, testing and running

| Task | Command |
|---|---|
| First-time setup | `setup_env.bat` (creates `.venv`, installs `requirements-dev.txt` + fyers-apiv3) |
| Check setup and login | `check.bat` |
| Run (production server) | `python run.py` or `run.bat` |
| Run with debugger | VS Code **F5** → "Trade Web (Flask)" |
| Tests | `.venv\Scripts\python -m pytest` |
| Lint | `.venv\Scripts\python -m ruff check app tests run.py check_setup.py` |

Testing approach:
- No test touches the network or the real `data/` folder: Fyers, NSE and Telegram are replaced by
  fakes, and clocks are injected so market-time logic (10:30, 14:30, 15:30, holidays, weekends) is
  tested deterministically.
- Templates render with `StrictUndefined`, so a template that reads a missing key fails the tests.
- Security tests send the exact headers browsers send (including `Origin: null`).

Deployment model: a single user's PC. Keep the process running during market hours (start before
09:20 IST) for the scanners, the 10:30 / 14:30 history captures and alerts.

### Building a release

```
.venv\Scripts\python build_package.py --verify
```

1. **Gates:** ruff and the full test suite must pass.
2. **Allow-list copy:** code, templates, static files, tests, docs, launchers, lock files and example
   settings only — never `fyersLogin.txt`, `telegram.txt`, `data/`, `logs/`, `.venv` or caches.
3. **Secret scan:** fails the build if any packaged file contains a value from this machine's real
   `fyersLogin.txt`, `telegram.txt` or cached access token, or anything shaped like a bot or access token.
4. **Output:** `dist/TradeWeb-<version>.zip` with `BUILD_INFO.json` (version, build time, Python, test
   result, SHA-256 per file) and `dist/TradeWeb-<version>.zip.sha256`.
5. **`--verify`:** extracts the zip into an empty temp folder, runs `setup_env.bat` (fresh `.venv` from
   `requirements.lock.txt`), checks every locked version installed exactly, runs the tests there, starts
   the server and checks `/health` and the pages.

The version lives in `app/__init__.py` (`__version__`) and is reported by `/health`.
`requirements.lock.txt` / `requirements-dev.lock.txt` pin the exact tested versions; to change a
dependency, edit `requirements.txt`, install, run the tests, then regenerate the lock files from the
tested `.venv`. Installation for users is described in [../INSTALL.md](../INSTALL.md).

The older `install_trade_web.py` (a self-extracting script) predates History, Index intraday trade,
Telegram alerts and these docs; it is not part of the package and shouldn't be used.
