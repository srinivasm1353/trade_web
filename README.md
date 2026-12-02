# Trade Web

Personal trading system: Fyers account dashboard now, trading journal and
intraday/swing stock scanner next.

Installing a release package (`TradeWeb-<version>.zip`): see [INSTALL.md](INSTALL.md).
Running it on a server at https://srinivasmunigala.in (GoDaddy VPS): see [deploy/godaddy-vps/DEPLOY.md](deploy/godaddy-vps/DEPLOY.md).

Developer documentation:
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — technology stack, architecture, modules, background
  jobs, data files, security, configuration
- [docs/API.md](docs/API.md) — every endpoint with request and response, plus the Fyers, Telegram and
  NSE calls the app makes

## Setup (once)

1. Install **Python 3.11 or newer** from python.org (tick *Add python.exe to PATH*).
2. Double-click **`setup_env.bat`**. It creates `.venv` and installs Flask, the
   Fyers SDK and the dev tools (pytest, ruff).
3. Make sure **`fyersLogin.txt`** in this folder has these six lines
   (key names are flexible; `=` or `:` both work):

   ```
   fy_id = XA12345
   app_id = ABCD1234EF-100
   secret_key = YOURAPPSECRET
   redirect_uri = https://trade.fyers.in/api-login/redirect-uri/index.html
   totp_key = ABCDEFGHIJKLMNOPQRSTUVWXYZ234567
   pin = 1234
   ```

   - `app_id`, `secret_key`, `redirect_uri` come from your app at https://myapi.fyers.in/dashboard
     (`redirect_uri` must match the app exactly).
   - `totp_key` is the secret shown when you enabled *External 2FA TOTP* in Fyers
     (My Account → Security), not the 6-digit code.

## Check

Double-click **`check.bat`** (macOS/Linux: `./check.sh`). It tests Python, packages,
`fyersLogin.txt`, the TOTP code, the connection to Fyers and the full login, and prints
exactly which step fails.

## Run

Double-click **`run.bat`** (macOS/Linux: `./run.sh`) → opens http://127.0.0.1:5000

### From a terminal

In the project folder (VS Code terminal, PowerShell or cmd), no `activate` needed:

```
python run.py                    # production server (Waitress), opens the browser
python run.py --port 5001        # another port
python run.py --no-browser       # don't open the browser
python run.py --debug            # Flask dev server with auto-reload
python run.py --help             # all options
```

`run.py` re-launches itself with the project's `.venv` Python if you start it with another
Python (e.g. `py run.py`). `run.bat` / `./run.sh` take the same options and also install any
missing packages first. Press **Ctrl+C** to stop. If the port is busy, it tells you and exits.

The app logs in automatically with TOTP, caches the access token for the day in
`data/access_token.json`, and logs in again the next day. Use **Reconnect Fyers**
to force a fresh login.

### Pages

- **Account**: profile, funds, positions and holdings.
- **Intraday**: *Index Spot* card (top left) with NIFTY 50 and BANK NIFTY spot price, day change
  in points and %, and open/high/low/previous close. It refreshes every 5 seconds during market
  hours (Mon–Fri 09:15–15:30 IST), every minute otherwise, and pauses while the browser tab is
  hidden. The dot next to the time turns amber if updates stop.
  Under each index: **Highest PE writers** and **Highest CE writers** - the strikes with the
  highest Put and Call open interest for the nearest expiry (commonly read as support and
  resistance), with today's change in OI, the expiry and the Put/Call ratio. The option chain
  covers 50 strikes either side of ATM and refreshes every 3 minutes (exchange OI updates every
  few minutes). An **edge** tag means the peak is at the end of that range.
- **Intraday → Day H5 / Day L5**: Nifty 200 stocks that **crossed** above H5 / below L5 in the
  **last 5 minutes**, using the daily zones from the "Volume Candle with FII/DII data" Pine Script:
  - H5 = day open + ADR(5)/2, L5 = day open − ADR(5)/2, where ADR(5) is the average
    (high − low) of the last 5 **completed** daily candles.
  - Crossed = the latest completed 5-minute candle closed beyond the level and the candle before it
    did not (Pine's `ta.crossover(close, H5)` / `ta.crossunder(close, L5)`). The day's first candle
    counts if it closes beyond the level.
  - The lists are replaced after every candle (scans run 8 seconds after each 5-minute close,
    09:20 … 15:30 IST, plus once at 15:36). The header shows which candle they are for.
  - Each row shows the sector (NSE's industry classification), the crossing candle's close, the
    level and how far beyond it the candle closed. An **H10**/**L10** tag means it also closed
    beyond that zone; hovering a row shows the day change and any earlier crossings today.
    Click a symbol to open its TradingView chart.
  - The final candle (15:25–15:30) is judged only by the live scan at 15:30:08. After the close,
    NSE publishes the official closing price (a 30-minute weighted average) and Fyers' data for
    the last candle then carries that price instead of the last trade. If the app wasn't running
    at 15:30, the lists show the last candle that can be verified (15:20–15:25) and say so.
  - Levels are the ones TradingView draws through the day. At the last bar of a session the
    TradingView script briefly includes that day's own range (the small hook at the right end
    of the zones), so its legend values on the final bar can differ slightly.
  - Results are saved in `data/scans/`, so restarting the app keeps the latest list.

- **Intraday → Index intraday trade**: captures every time **NIFTY 50** or **BANK NIFTY** crosses
  **Day H5** or **Day L5** on the **5-minute** chart:
  - Levels are the same Pine Script daily zones as the stock lists: H5/L5 = day open ± ADR(5)/2
    (H10/L10 with ADR(10)), where ADR is the average range of the last 5 (10) completed days and the
    day open is the index's opening value (the open of the 09:15 candle).
  - **Crossed above H5**: a 5-minute candle closed above H5 and the candle before did not.
    **Crossed below L5**: a candle closed below L5 and the one before did not. The day's first candle
    counts if it closes beyond. Every crossing of the day is kept, including repeat crossings.
  - Each capture shows the candle, the **captured price** (that candle's close), the level, how far
    beyond it closed, an H10/L10 tag if it also closed beyond that zone, and **Since**: the points moved
    from the capture to the latest 5-minute close in the signal's direction (+ continued, − reversed).
  - Cards show each index's levels, day high/low and where it is now (above H5 / between / below L5).
  - Checked 8 seconds after every 5-minute candle (2 Fyers calls, plus 2 once a day for the daily
    ranges). Each check re-reads the whole day's candles, so crossings that happened while the app was
    off are still captured when it starts (tagged **found HH:MM**). As with the stock lists, the final
    15:25–15:30 candle is only judged live at 15:30.
  - Every session is saved in `data/index_trades/` and earlier sessions are listed under the day's
    captures.
  - **Telegram alerts**: every new capture is also sent to Telegram (index, direction, candle, price,
    level, distance, H10/L10). See *Telegram alerts* below to set it up. Each capture is alerted once
    (restarts don't repeat it); failed sends are retried; a capture found more than 15 minutes after
    its candle closed (app started late) is shown on the page but not alerted. The page shows whether
    alerts are on and each capture's alert state.

### Telegram alerts

1. In Telegram, open **@BotFather**, send `/newbot` and follow the steps. It gives you a **bot token**
   like `123456789:AAH…`.
2. Open a chat with your new bot and send it any message (a bot can only message people who have
   messaged it first).
3. Find your **chat id**: open `https://api.telegram.org/bot<your token>/getUpdates` in a browser and
   read `"chat":{"id": …}` - or ask **@userinfobot**. For a group, add the bot to the group; group ids
   start with `-`.
4. Create **`telegram.txt`** next to `run.py` (it's git-ignored, like `fyersLogin.txt`):

   ```
   bot_token = 123456789:AAH...
   chat_id = 987654321
   ```

   (Or set the environment variables `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.)
5. On **Intraday → Index intraday trade**, click **Send test alert**. It re-reads `telegram.txt`, so no
   restart is needed, and tells you exactly what's wrong if Telegram refuses.

The bot token is never shown on a page or written to the log.

- **Swing → Daily Chart for Swing**: Nifty 500 stocks whose **daily close** is within **0.5%**
  of **Month-H5** or **Month-L5** (either side), using the Pine Script's monthly zones as they
  appear on a daily chart:
  - Month-H5 = month open + AMR(5)/2, Month-L5 = month open − AMR(5)/2, where the month open is
    the first trading day's open and AMR(5) is the average (high − low) of the last 5
    **completed** months (built from daily candles).
  - The close is the daily candle close (NSE's official closing price), so the scan runs every
    trading day at **16:00 IST**, after closing prices are published. If the app wasn't running
    then, it runs at start-up. **Run now** re-runs it outside market hours.
  - Filter chips show stocks near Month-H5 or Month-L5 only; *above/below* says which side of the
    level the close is. Click a symbol to open its daily chart on TradingView.
  - Monthly levels are fetched once a month (one call per stock, ~13 minutes for 500 stocks within
    Fyers' limits) and cached in `data/monthly_levels.json`; every other evening needs only 10
    quote calls. Results are saved in `data/swing/`.
  - The Nifty 500 list is downloaded weekly from NSE into `data/nifty500.csv`. If NSE can't be
    reached and there's no earlier copy, save NSE's `ind_nifty500list.csv` there yourself.
  - On the last trading day of a month TradingView's final daily bar briefly includes that month's
    own range; the app uses the levels that apply through the month.

- **History → Nifty Weekly**: for every NIFTY 50 weekly expiry, the strikes with the highest Put (PE)
  and highest Call (CE) open interest, and how their option prices moved by expiry:
  - **The series**: NIFTY 50 weekly options expire every **Tuesday** - or the trading day before if
    Tuesday is a holiday (the date comes from Fyers' option chain). The next series starts the day
    after: **day one** is the first trading day after the previous expiry, normally Wednesday.
  - **10:30 IST on day one**: from the option chain of that series' expiry, the strike with the highest
    PE OI and the strike with the highest CE OI are captured with their option prices.
  - The two strikes (the exact option contracts) are then **fixed until expiry**.
  - **14:30 IST on expiry day**: the price of the same two contracts is captured.
  - One row per expiry: each leg's 10:30 and 14:30 prices, the change, and the combined PE + CE premium.
    A **holiday** tag marks an expiry moved off Tuesday. While a series is open, the page also shows
    the current price of its two contracts.
  - Prices are the last traded price at that minute (live, or the close of the 1-minute candle ending
    then).
  - **Starting the history**: the first series (history empty) is captured at the next 10:30 on a
    trading day and marked **mid-series**, since its day one has already passed. Every later series is
    captured on its own day one.
  - If the app wasn't running at 10:30 but starts later on day one (before 15:30), the strikes come
    from the OI at that time and the prices are the 10:30 prices from 1-minute candles; the row is
    marked **late**. A missed 14:30 is filled from 1-minute candles (**backfilled**). If day one was
    missed completely, or the app was off for whole series, each of those expiries is still listed
    as **Missed** - the app never guesses a strike from a later day's OI.
  - Uses about 3 Fyers calls at 10:30 each trading day and 1-3 on expiry day. Saved in
    `data/history/nifty_weekly.json` (one record per expiry).

- **History → Bank Nifty Expiry**: the same capture for **BANK NIFTY monthly** options.
  - **Expiry**: the **last Tuesday of the month**, or the trading day before if that Tuesday is a
    holiday (e.g. Mon 23 Nov 2026, Mon 25 Jan 2027). The date comes from Fyers' option chain.
  - **Day one**: the first trading day after the previous monthly expiry, normally the Wednesday after
    it. The strikes with the highest PE and CE OI are captured at **10:30 IST on day one** and stay
    fixed for the whole month; the same two contracts are priced at **14:30 IST on expiry day**.
  - Late, backfilled, mid-series and missed rules are the same as Nifty Weekly, with one row per monthly
    expiry. Saved in `data/history/banknifty_monthly.json`.

### Fyers API limits

From 16 Oct 2026 Fyers allows **50 market-data calls/minute and 5,000/day** on the Standard
plan, and blocks you for the day if the per-minute limit is exceeded more than 3 times. The app
throttles every call before sending it (40/min, 4/sec, 4,500/day) and shows the day's usage
under the Intraday lists. A typical day uses roughly 2,000–3,000 calls:
- ~200 once a day for daily ranges (cached in `data/daily_candles.json`)
- 4 per scan to quote all 200 stocks (50 per call)
- 5-minute candles only where a crossing is possible and the quote can't settle it (price near
  a level) - the scanner remembers which side of each level every stock last closed on
- index card: at most 4 a minute however many tabs are open
- option chains: 2 every 3 minutes (~250 a day)
- Swing: 10 a day, plus ~500 once a month for the monthly levels

On the **Prime** plan, set the environment variable `FYERS_PLAN=prime` before starting
(e.g. `set FYERS_PLAN=prime` then `run.bat`) to use its higher limits.

The first start of a day takes about 5 minutes to load the daily ranges for 200 stocks within the
limits. Starting the app before 09:00 (or leaving it running overnight) avoids the wait.

The Nifty 200 list is downloaded from NSE weekly (`data/nifty200.csv`); if that fails, the copy
bundled with the app is used.

JSON endpoints for scripts: `/api/profile`, `/api/funds`, `/api/holdings`, `/api/positions`, `/api/intraday/indices`, `/api/intraday/scan`, `/api/intraday/index-trade`, `/api/history/nifty-weekly`, `/api/history/banknifty-monthly`.

## How it handles problems

- **Missing or renamed fields from Fyers** show as "-" instead of crashing. All API
  data is cleaned up in `app/viewmodels.py` before the page sees it.
- **One section fails** (for example a Fyers rate limit on positions): only that card shows the
  error; the rest of the page still loads.
- **Network trouble**: every Fyers call has a 15-second timeout and safe retries.
- **Expired token**: the app logs in again automatically, once.
- **Failed login** (wrong PIN/TOTP): it waits 60 seconds before retrying by itself, so it doesn't
  repeatedly send wrong details to Fyers. Click **Try again** after fixing the problem.
- **Errors** are written to `logs/app.log` (rotated at 1 MB, 5 files kept). Error pages show a
  reference code you can search for in the log.
- **Server**: runs on Waitress, a production WSGI server, bound to 127.0.0.1 only. Requests from
  other hosts or other websites are rejected.
- `/health` returns the app status as JSON.

## Development

- Open the folder in VS Code; it picks up `.venv` and offers the recommended extensions.
  Press **F5** to run the app with the debugger (*Trade Web (Flask)*).
- Tests: `.venv\Scripts\python -m pytest` (renders templates in strict mode, so a template that
  reads a missing field fails the tests instead of crashing for you)
- Lint/format: `.venv\Scripts\ruff check .` / `ruff format .`

## Layout

```
app/
  __init__.py        Flask app and routes
  config.py          reads fyersLogin.txt
  fyers_service.py   TOTP login, token cache, Fyers API calls
  viewmodels.py      cleans Fyers responses for the page
  scanner.py         Day H5 / Day L5 scanner (Pine Script levels)
  index_trade.py     Intraday: NIFTY 50 / BANK NIFTY crossing Day H5 / L5 (5-minute)
  notify.py          Telegram alerts (reads telegram.txt)
  swing.py           Swing: Nifty 500 near Month-H5 / Month-L5
  history.py         History: highest PE/CE writers, 10:30 on day one -> 14:30 on expiry
                     (Nifty Weekly: every Tuesday; Bank Nifty Expiry: last Tuesday of the month)
  ratelimit.py       keeps API usage inside Fyers' limits
  universe.py        Nifty 200 / Nifty 500 lists
  data/nifty200.csv  bundled Nifty 200 list
  static/js/         live refresh for the Intraday page
  templates/         HTML pages
  static/css/        styling
data/                cached access token (git-ignored)
logs/                Fyers SDK logs
tests/               pytest tests (no live Fyers calls)
run.py               entry point
```

## Security

- The server only listens on 127.0.0.1, so it isn't reachable from other devices.
- `fyersLogin.txt`, `telegram.txt` and the token file are in `.gitignore`. Never commit or share them.
