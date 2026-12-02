# Trade Web — API Reference

Every HTTP endpoint the app serves, with its request and response, followed by the outbound calls
the app makes to Fyers, Telegram and NSE.

The examples were produced by calling the running code (the real Flask app, scanners and trackers)
with the test suite's fictional market data, so field names and shapes are exact. Account values
(names, PAN, balances) are made up.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the technology stack and how the pieces fit together.

**Contents**

1. [Conventions](#1-conventions)
2. [Endpoints](#2-endpoints) — [index](#endpoint-index)
3. [Outbound: Fyers API](#3-outbound-fyers-api)
4. [Outbound: Telegram Bot API](#4-outbound-telegram-bot-api)
5. [Outbound: NSE constituent lists](#5-outbound-nse-constituent-lists)

---

## 1. Conventions

| | |
|---|---|
| Base URL | `http://127.0.0.1:5000` (or `http://localhost:5000`; port set by `--port`) |
| Reachability | This PC only. Any other `Host` header gets `400 Bad Request`. |
| Authentication | None. The server trusts the local user; Fyers is logged in server-side. |
| Formats | JSON endpoints return `application/json` (UTF-8). Pages return `text/html`. |
| Caching | Every response except `/static/*` has `Cache-Control: no-store`. |
| Times | All times are IST (UTC+05:30). Display strings such as `"09:35"` or `"Wed 02 Dec 2026"` are pre-formatted for the UI. |
| Numbers | JSON numbers are floats; `null` means unknown/unavailable. Endpoints marked *pre-formatted* return display strings (e.g. `"24,310.50"`). |
| Rate of polling | The UI polls the JSON endpoints every 5–20 s. JSON list endpoints read in-memory snapshots and make **no** Fyers call; the few that do are noted. |

### POST requests (CSRF rule)

`POST` endpoints are meant for the app's own buttons. A request is accepted when:

- it carries `Sec-Fetch-Site: same-origin` (what every modern browser sends from the app's pages), or
- it has no `Sec-Fetch-Site`, and its `Origin` (or `Referer`) is this app's own host, or it has
  neither header (e.g. `curl` on this PC).

Anything else — another site, `Sec-Fetch-Site: cross-site | same-site | none`, or `Origin: null`
without `Sec-Fetch-Site` — gets **403**.

```bash
curl -X POST http://127.0.0.1:5000/reconnect -i     # allowed: no Origin, same machine
```

### Error format

JSON endpoints (`/api/*`) return errors as:

```json
{"s": "error", "message": "<what went wrong>"}
```

Unexpected server errors also include a reference to search for in `logs/app.log`:

```json
{"s": "error", "message": "Internal error", "ref": "fbbad5d3"}
```

Pages return the same errors as an HTML error page.

| Status | When |
|---|---|
| 400 | `Host` header is not `127.0.0.1` / `localhost` |
| 403 | POST from another site (see CSRF rule) |
| 404 | Unknown endpoint, or unknown history product key |
| 409 | `POST /api/swing/run` while a run is in progress or during market hours |
| 500 | Unexpected error (with `ref`) |
| 502 | Couldn't log in to Fyers / credentials problem (`message` says which step failed) |

---

## 2. Endpoints

### Endpoint index

| Method | Path | Returns | Calls Fyers? |
|---|---|---|---|
| GET | [`/health`](#21-get-health) | JSON status | No |
| GET | [`/api/profile`](#22-get-apiprofile) | Fyers profile (raw) | Yes |
| GET | [`/api/funds`](#23-get-apifunds) | Fyers funds (raw) | Yes |
| GET | [`/api/holdings`](#24-get-apiholdings) | Fyers holdings (raw) | Yes |
| GET | [`/api/positions`](#25-get-apipositions) | Fyers positions (raw) | Yes |
| GET | [`/api/intraday/indices`](#26-get-apiintradayindices) | Index spot + highest OI writers (pre-formatted) | Cached (15 s / 3 min) |
| GET | [`/api/intraday/scan`](#27-get-apiintradayscan) | Nifty 200 Day H5 / L5 lists | No |
| GET | [`/api/intraday/index-trade`](#28-get-apiintradayindex-trade) | NIFTY / BANK NIFTY H5/L5 captures | No |
| GET | [`/api/swing`](#29-get-apiswing) | Nifty 500 near Month-H5 / L5 | No |
| GET | [`/api/history/{key}`](#210-get-apihistorykey) | Option-writer history per expiry | Cached quote (60 s) for the open series |
| POST | [`/api/swing/run`](#211-post-apiswingrun) | Starts a Swing run → redirect | No (the run does) |
| POST | [`/reconnect`](#212-post-reconnect) | Forgets the Fyers token → redirect | No (next request logs in) |
| POST | [`/telegram/test`](#213-post-telegramtest) | Sends a Telegram test message → redirect | No (Telegram) |
| GET | [Pages](#214-pages-html) `/`, `/intraday`, `/intraday/index-trade`, `/swing`, `/history`, `/history/{key}` | HTML | Some |
| GET | `/favicon.ico` | 301 → `/static/favicon.svg` | No |
| GET | `/static/{path}` | CSS, JS, SVG | No |

---

### 2.1 GET `/health`

Liveness check. Never calls Fyers.

**Request**
```http
GET /health HTTP/1.1
Host: 127.0.0.1:5000
```

**Response `200`**
```json
{
  "fyers_connected": true,
  "status": "ok",
  "token_created_at": "26 Nov 2026, 09:00 AM"
}
```

| Field | Type | Meaning |
|---|---|---|
| `status` | string | Always `"ok"` when the server answers |
| `fyers_connected` | bool | A logged-in Fyers session exists in this process (`false` until the first Fyers call after start) |
| `token_created_at` | string \| null | When today's cached access token was created |

---

### 2.2 GET `/api/profile`

Fyers' profile response, unchanged. **Fyers call:** `GET /api/v3/profile` (user API budget).

**Response `200`**
```json
{
  "code": 200,
  "data": {
    "PAN": "ABCDE1234F",
    "ddpi_enabled": false,
    "display_name": null,
    "email_id": "s@example.com",
    "fy_id": "XA12345",
    "mobile_number": "9876543210",
    "mtf_enabled": false,
    "name": "SAMPLE USER",
    "pin_change_date": "",
    "pwd_change_date": null,
    "totp": true
  },
  "message": "",
  "s": "ok"
}
```

> Contains unmasked personal data (PAN, e-mail, mobile). The Account page masks these; this endpoint
> does not.

**Response `502`** (login failed — the message names the failing step)
```json
{"message": "Verify PIN: Please provide a valid pin (check pin)", "s": "error"}
```

A Fyers-side error that isn't a login problem (e.g. rate limit) is returned with status 200 and
Fyers' own `{"s": "error", "code": ..., "message": ...}` body.

---

### 2.3 GET `/api/funds`

Fyers' funds response, unchanged. **Fyers call:** `GET /api/v3/funds`.

**Response `200`**
```json
{
  "code": 200,
  "fund_limit": [
    {"commodityAmount": 0, "equityAmount": 250000.0,  "id": 1,  "title": "Total Balance"},
    {"commodityAmount": 0, "equityAmount": 69499.75,  "id": 2,  "title": "Utilized Amount"},
    {"commodityAmount": 0, "equityAmount": 250000.0,  "id": 3,  "title": "Clear Balance"},
    {"commodityAmount": 0, "equityAmount": -320.0,    "id": 4,  "title": "Realized Profit and Loss"},
    {"commodityAmount": 0, "equityAmount": 180500.25, "id": 10, "title": "Available Balance"}
  ],
  "message": "",
  "s": "ok"
}
```

---

### 2.4 GET `/api/holdings`

Fyers' holdings response, unchanged. **Fyers call:** `GET /api/v3/holdings`.

**Response `200`**
```json
{
  "code": 200,
  "holdings": [
    {
      "costPrice": 3500,
      "holdingType": "T1",
      "ltp": 3652.05,
      "marketVal": 36520.5,
      "pl": 1520.5,
      "quantity": 10,
      "symbol": "NSE:TCS-EQ"
    }
  ],
  "message": "",
  "overall": {
    "count_total": 1,
    "pnl_perc": 4.34,
    "total_current_value": 36520.5,
    "total_investment": 35000.0,
    "total_pl": 1520.5
  },
  "s": "ok"
}
```

---

### 2.5 GET `/api/positions`

Fyers' positions response, unchanged. **Fyers call:** `GET /api/v3/positions`.

**Response `200`**
```json
{
  "code": 200,
  "message": "",
  "netPositions": [
    {
      "ltp": 809.2,
      "netAvg": 812.4,
      "netQty": 100,
      "pl": -320.0,
      "productType": "INTRADAY",
      "realized_profit": 0,
      "symbol": "NSE:SBIN-EQ",
      "unrealized_profit": -320.0
    }
  ],
  "overall": {
    "count_open": 1,
    "count_total": 1,
    "pl_realized": 0,
    "pl_total": -320.0,
    "pl_unrealized": -320.0
  },
  "s": "ok"
}
```

**Response `500`** (unexpected error; search the `ref` in `logs/app.log`)
```json
{"message": "Internal error", "ref": "fbbad5d3", "s": "error"}
```

---

### 2.6 GET `/api/intraday/indices`

NIFTY 50 and BANK NIFTY spot, and the highest-OI option writers for the nearest expiry. Used by the
Index Spot card's auto-refresh. **All values are pre-formatted display strings.**

**Fyers calls (cached, shared by all tabs):** quotes for both indices — at most every 15 s during
market hours (5 min otherwise); option chain per index (50 strikes each side of ATM) — at most every
3 min during market hours (30 min otherwise).

**Response `200`**
```json
{
  "message": null,
  "rows": [
    {
      "key": "nifty",
      "price": "24,310.50",
      "change": "+152.35",
      "change_pct": "+0.63%",
      "tone": "up",
      "open": "24,180.00",
      "high": "24,342.10",
      "low": "24,150.25",
      "prev_close": "24,158.15",
      "error": null,
      "oi": {
        "error": null,
        "expiry": "02 Dec",
        "pcr": "0.90",
        "pe": {"strike": "24,000", "oi": "89.6 L", "oich": "+12.5 L", "tone": "up",   "edge": false},
        "ce": {"strike": "24,500", "oi": "73.4 L", "oich": "-3.0 L",  "tone": "down", "edge": false}
      }
    },
    {
      "key": "banknifty",
      "price": "52,390.75",
      "change": "-210.40",
      "change_pct": "-0.40%",
      "tone": "down",
      "open": "52,610.00",
      "high": "52,700.00",
      "low": "52,301.20",
      "prev_close": "52,601.15",
      "error": null,
      "oi": {
        "error": null,
        "expiry": "02 Dec",
        "pcr": "0.90",
        "pe": {"strike": "52,000", "oi": "89.4 L", "oich": "+12.5 L", "tone": "up",   "edge": false},
        "ce": {"strike": "53,000", "oi": "73.6 L", "oich": "-3.0 L",  "tone": "down", "edge": false}
      }
    }
  ],
  "s": "ok",
  "updated_at": "09:49:05 PM"
}
```

| Field | Meaning |
|---|---|
| `s` | `"ok"`, or `"error"` with `message` when the quotes call failed |
| `rows[].tone` | `up` / `down` / `""` — CSS class for the change |
| `rows[].error` | Per-index problem (e.g. `"Quote unavailable"`), else `null` |
| `oi.pe` / `oi.ce` | Strike with the highest Put / Call open interest; `null` if unavailable |
| `oi.*.oi`, `oi.*.oich` | Open interest and today's change, in Indian units (`L` = lakh, `Cr` = crore) |
| `oi.*.edge` | `true` when the peak is at the edge of the fetched strikes (true peak may be further out) |
| `oi.pcr` | Put/Call ratio of total open interest, or `"-"` |

**Response `502`** — `{"s": "error", "message": "<login problem>"}`.

---

### 2.7 GET `/api/intraday/scan`

Nifty 200 stocks that crossed Day H5 / Day L5 in the **latest completed 5-minute candle**, from the
background scanner. No Fyers call.

**Response `200`**
```json
{
  "H5": [
    {
      "symbol": "XUP",
      "fyers": "NSE:XUP-EQ",
      "name": "XUP Ltd",
      "sector": "IT",
      "industry": "Information Technology",
      "candle": "10:30",
      "close": 1012.0,
      "level": 1010.0,
      "ltp": 1012.0,
      "dist_pct": 0.19801980198019803,
      "chg_pct": 1.0,
      "past10": false,
      "earlier_crossings": 0
    }
  ],
  "L5": [
    {
      "symbol": "XDOWN",
      "fyers": "NSE:XDOWN-EQ",
      "name": "XDOWN Ltd",
      "sector": "Financials",
      "industry": "Financial Services",
      "candle": "10:30",
      "close": 987.0,
      "level": 990.0,
      "ltp": 987.0,
      "dist_pct": -0.30303030303030304,
      "chg_pct": 1.0,
      "past10": false,
      "earlier_crossings": 0
    }
  ],
  "session": "26 Nov 2026",
  "live": true,
  "status": "Live",
  "window": "10:30–10:35",
  "last_scan": "10:35:08 AM",
  "next_scan": "10:40 AM",
  "progress": null,
  "levels_count": 5,
  "universe": "6 stocks · NSE list of 23 Nov 2026",
  "notes": ["1 stocks have no levels yet (no open price or fewer than 5 days of history)"],
  "usage": {"used_today": 1234, "daily_limit": 4500, "per_minute": 40, "last_minute": 6, "paused": false}
}
```

| Field | Meaning |
|---|---|
| `H5`, `L5` | Crossings in the latest candle, strongest move first |
| `candle` | Start time of the crossing candle |
| `close` / `level` / `dist_pct` | Candle close, the H5 or L5 level, and % beyond it |
| `past10` | Also closed beyond H10 / L10 |
| `earlier_crossings` | Times this stock crossed the same level earlier today |
| `window` | The candle these lists are for |
| `live` | The session is today and the market is open |
| `progress` | `[done, total]` while daily ranges load, else `null` |
| `usage` | Fyers Data-API calls used today (`paused`: rate-limit cool-down active) |

---

### 2.8 GET `/api/intraday/index-trade`

NIFTY 50 / BANK NIFTY crossings of Day H5 / Day L5 on 5-minute candles: the latest session's levels
and every capture, earlier sessions, and Telegram alert status. No Fyers call.

**Response `200`**
```json
{
  "status": "Live",
  "next_run": "09:45:08 AM",
  "latest_end": 1796184600,
  "today": {
    "session": "Wed 02 Dec 2026",
    "candle": "09:35–09:40",
    "indices": [
      {
        "key": "nifty",
        "label": "NIFTY 50",
        "tv": "NSE:NIFTY",
        "levels": {"open": 26000.0, "adr5": 200.0, "adr10": 300.0,
                   "h5": 26100.0, "l5": 25900.0, "h10": 26150.0, "l10": 25850.0},
        "close": 26200.0,
        "high": 26200.0,
        "low": 26000.0,
        "as_of": "09:35",
        "state": "Above H5"
      },
      {
        "key": "banknifty",
        "label": "BANK NIFTY",
        "tv": "NSE:BANKNIFTY",
        "levels": {"open": 60000.0, "adr5": 600.0, "adr10": 800.0,
                   "h5": 60300.0, "l5": 59700.0, "h10": 60400.0, "l10": 59600.0},
        "close": 59500.0,
        "high": 60000.0,
        "low": 59500.0,
        "as_of": "09:35",
        "state": "Below L5"
      }
    ],
    "rows": [
      {
        "index": "BANK NIFTY", "key": "banknifty", "tv": "NSE:BANKNIFTY",
        "side": "L5", "word": "below", "candle": "09:20–09:25",
        "close": 59650.0, "level": 59700.0, "dist": -50.0, "past10": false,
        "move": 150.0, "live": true, "found": "09:25", "alert": "sent"
      },
      {
        "index": "NIFTY 50", "key": "nifty", "tv": "NSE:NIFTY",
        "side": "H5", "word": "above", "candle": "09:20–09:25",
        "close": 26120.0, "level": 26100.0, "dist": 20.0, "past10": false,
        "move": 80.0, "live": true, "found": "09:25", "alert": "sent"
      }
    ],
    "notes": []
  },
  "history": [],
  "telegram": {
    "enabled": true,
    "chat": "…4321",
    "sent": 3,
    "failed": 0,
    "last_error": null,
    "problem": ""
  }
}
```

| Field | Meaning |
|---|---|
| `status` | `Live`, `Market closed - final for this session`, `Waiting for the first 5-minute candle (closes 09:20)`, `No trading today (holiday)`, `Run failed: …`, `Waiting for Fyers login: …` |
| `latest_end` | Epoch seconds of the end of the latest checked candle; the page reloads when it changes |
| `today` | Latest session (today during market hours); `null` before the first capture ever |
| `indices[].state` | `Above H5`, `Below L5` or `Between L5 and H5`, from the latest 5-minute close |
| `indices[].levels` | `null` if the index has fewer than 5 completed days of history |
| `rows[]` | Every crossing of the session, in time order |
| `rows[].close` | **Captured price** — close of the crossing candle |
| `rows[].dist` | Points beyond the level (+ above H5, − below L5) |
| `rows[].move` | Points from the capture to the latest 5-minute close **in the signal's direction** (+ continued, − reversed) |
| `rows[].live` | Found within ~2 minutes of the candle closing; otherwise `found` is when it was found later |
| `rows[].alert` | `off` (Telegram not set up), `pending`, `sent`, `failed`, `too_old` (found > 15 min late) |
| `history[]` | Up to 30 earlier sessions, same shape as `today` (`move` is to that day's last close) |
| `telegram` | Alert settings status; never contains the bot token |

---

### 2.9 GET `/api/swing`

Nifty 500 stocks whose daily close is within 0.5 % of Month-H5 or Month-L5. No Fyers call.

**Response `200`**
```json
{
  "session": "26 Nov 2026",
  "month": "Nov 2026",
  "generated_at": "26 Nov 04:00 PM",
  "rows": [
    {
      "symbol": "SBIN", "name": "SBIN Ltd", "sector": "Financials", "industry": "Financial Services",
      "close": 1052.0, "chg_pct": 0.8, "month_open": 1000.0,
      "zone": "Month-H5", "level": 1050.0, "dist_pct": 0.19047619047619047, "side": "above"
    },
    {
      "symbol": "TCS", "name": "TCS Ltd", "sector": "Financials", "industry": "Financial Services",
      "close": 948.0, "chg_pct": 0.8, "month_open": 1000.0,
      "zone": "Month-L5", "level": 950.0, "dist_pct": -0.21052631578947367, "side": "below"
    },
    {
      "symbol": "INFY", "name": "INFY Ltd", "sector": "Financials", "industry": "Financial Services",
      "close": 1046.0, "chg_pct": 0.8, "month_open": 1000.0,
      "zone": "Month-H5", "level": 1050.0, "dist_pct": -0.38095238095238093, "side": "below"
    }
  ],
  "notes": ["1 stocks have no monthly levels (fewer than 5 completed months of history, or their data couldn't be loaded)"],
  "universe": "5 stocks · test",
  "status": "Done",
  "running": false,
  "progress": null,
  "next_run": "Fri 27 Nov 04:00 PM",
  "market_hours": false
}
```

Rows are sorted by `|dist_pct|`. While a run is in progress `running` is `true` and `progress` is
`[done, total]` during the monthly-levels load.

---

### 2.10 GET `/api/history/{key}`

Option-writer history: for each expiry, the highest-PE-OI and highest-CE-OI strikes captured at
10:30 on day one and their prices at 14:30 on expiry day.

| `key` | Product | Cycle |
|---|---|---|
| `nifty-weekly` | NIFTY 50 weekly options | Every Tuesday (holiday → previous trading day) |
| `banknifty-monthly` | BANK NIFTY monthly options | Last Tuesday of the month (holiday → previous trading day) |

**Fyers call:** while a series is open, a quote for its two option contracts (cached 60 s during
market hours, 15 min otherwise) to fill `live`.

**Request**
```http
GET /api/history/banknifty-monthly HTTP/1.1
Host: 127.0.0.1:5000
```

**Response `200`**
```json
{
  "status": "Tracking expiry Tue 29 Dec - 14:30 capture on expiry day",
  "next": "14:30 expiry-day capture · Tue 29 Dec 02:30 PM",
  "live": {"pe": 70.0, "ce": 45.0, "at": "09:49 PM", "error": null},
  "open": { "...": "same object as rows[0] below" },
  "rows": [
    {
      "status": "open",
      "status_label": "Waiting for expiry",
      "day_one": "Wed 25 Nov 2026",
      "expiry": "Tue 29 Dec 2026",
      "expiry_shifted": false,
      "mid_series": true,
      "entry_at": "Wed 02 Dec 10:30 AM",
      "entry_late": false,
      "entry_source": "live",
      "entry_spot": 25600.0,
      "pcr": 0.9,
      "exit_at": "",
      "exit_late": false,
      "exit_source": "",
      "exit_spot": null,
      "pe": {
        "symbol": "NSE:BANKNIFTY26122925000PE", "strike": 25000.0, "oi": 9000000.0, "oich": 120000.0,
        "edge": false, "entry": 89.7, "exit": null, "change": null, "change_pct": null
      },
      "ce": {
        "symbol": "NSE:BANKNIFTY26122926000CE", "strike": 26000.0, "oi": 9000000.0, "oich": 120000.0,
        "edge": false, "entry": 60.25, "exit": null, "change": null, "change_pct": null
      },
      "total_entry": 149.95,
      "total_exit": null,
      "total_change": null,
      "total_change_pct": null,
      "notes": ["History started on Wed 02 Dec; this series began on Wed 25 Nov, so its strikes are from Wed 02 Dec 10:30 AM."]
    }
  ]
}
```

A **closed** expiry (from `GET /api/history/nifty-weekly`, `rows[1]`):
```json
{
  "status": "closed",
  "status_label": "Closed",
  "day_one": "Wed 25 Nov 2026",
  "expiry": "Tue 01 Dec 2026",
  "expiry_shifted": false,
  "mid_series": true,
  "entry_at": "Mon 30 Nov 10:30 AM",
  "entry_late": false,
  "entry_source": "live",
  "entry_spot": 25600.0,
  "pcr": 0.9,
  "exit_at": "Tue 01 Dec 02:30 PM",
  "exit_late": false,
  "exit_source": "live",
  "exit_spot": 25480.0,
  "pe": {
    "symbol": "NSE:NIFTY26120125000PE", "strike": 25000.0, "oi": 9000000.0, "oich": 120000.0,
    "edge": false, "entry": 89.7, "exit": 4.1, "change": -85.60000000000001, "change_pct": -95.42920847268674
  },
  "ce": {
    "symbol": "NSE:NIFTY26120126000CE", "strike": 26000.0, "oi": 9000000.0, "oich": 120000.0,
    "edge": false, "entry": 60.25, "exit": 0.35, "change": -59.9, "change_pct": -99.41908713692946
  },
  "total_entry": 149.95,
  "total_exit": 4.449999999999999,
  "total_change": -145.5,
  "total_change_pct": -97.0323441147049,
  "notes": ["History started on Mon 30 Nov; this series began on Wed 25 Nov, so its strikes are from Mon 30 Nov 10:30 AM."]
}
```

| Field | Meaning |
|---|---|
| `status` (row) | `open`, `closed`, `missed` (day one missed — no strikes), `exit_missed` (14:30 price unavailable) |
| `rows` | Newest expiry first; `open` is the current series or `null` |
| `day_one` | First trading day after the previous expiry |
| `expiry_shifted` | Expiry isn't a Tuesday (moved by a holiday) |
| `mid_series` | Captured after day one because the history started mid-series |
| `entry_late` / `exit_late` | Captured after 10:32 / 14:32 |
| `entry_source` / `exit_source` | `live` or `1-minute candles` (back-filled price at exactly 10:30 / 14:30) |
| `pe` / `ce` | The fixed contracts: Fyers symbol, strike, OI at capture, prices, change = exit − entry |
| `total_*` | PE + CE premium at entry / exit and its change |
| `live` | Current price of the open series' two contracts (`error` set if unavailable) |
| `next` | Next scheduled capture |

**Response `404`** (unknown key)
```json
{"message": "Unknown history page", "s": "error"}
```

---

### 2.11 POST `/api/swing/run`

Starts the Swing scan now (outside market hours only). Used by the *Run now* button.

**Request**
```http
POST /api/swing/run HTTP/1.1
Host: 127.0.0.1:5000
Origin: http://127.0.0.1:5000
Sec-Fetch-Site: same-origin
Content-Length: 0
```

**Response `303`** — `Location: /swing`

**Response `409`**
```json
{"message": "A run is already in progress, or the market is open (runs after 16:00 IST).", "s": "error"}
```

**Response `403`** (from another site, e.g. `Origin: https://evil.example`, `Sec-Fetch-Site: cross-site`)
```json
{"message": "You don't have the permission to access the requested resource. It is either read-protected or not readable by the server.", "s": "error"}
```

---

### 2.12 POST `/reconnect`

Forgets the current Fyers session and deletes `data/access_token.json`; the next request logs in
with TOTP immediately (bypassing the 60 s failed-login cool-down). Used by *Reconnect Fyers*.

**Request**
```http
POST /reconnect HTTP/1.1
Host: 127.0.0.1:5000
Origin: http://127.0.0.1:5000
Sec-Fetch-Site: same-origin
Content-Length: 0
```

**Response `303`** — `Location: /`

---

### 2.13 POST `/telegram/test`

Re-reads `telegram.txt` (no restart needed) and sends a test message synchronously. Used by
*Send test alert* on the Index intraday trade page.

**Request**
```http
POST /telegram/test HTTP/1.1
Host: 127.0.0.1:5000
Origin: http://127.0.0.1:5000
Sec-Fetch-Site: same-origin
Content-Length: 0
```

**Response `303`**
- success: `Location: /intraday/index-trade?telegram_test=ok`
- failure: `Location: /intraday/index-trade?telegram_test=<reason>`, e.g.
  `Telegram: Bad Request: chat not found`, `Telegram: Unauthorized`,
  `Network error: ConnectionError`, `Not set up - add telegram.txt (see README)`.

The page shows the result next to the button. The reason never contains the bot token.

---

### 2.14 Pages (HTML)

| Path | Page | Fyers calls when opened |
|---|---|---|
| `/` | Account: profile, funds, positions, holdings | profile, funds, holdings, positions |
| `/intraday` | Intraday → Stocks H5 / L5 (+ Index Spot card) | cached index quotes + option chains |
| `/intraday/index-trade` | Intraday → Index intraday trade. Optional query `telegram_test` shows a test result. | none |
| `/swing` | Daily Chart for Swing | none |
| `/history` | `302` → `/history/nifty-weekly` | none |
| `/history/{key}` | History → Nifty Weekly / Bank Nifty Expiry (`404` for an unknown key) | cached quote for the open series |

Every page response carries:

```http
Content-Type: text/html; charset=utf-8
Content-Security-Policy: default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; frame-ancestors 'none'; form-action 'self'
X-Frame-Options: DENY
X-Content-Type-Options: nosniff
Referrer-Policy: same-origin
Cache-Control: no-store
```

If Fyers login fails, `/` and `/intraday` return `502` with an HTML page explaining which login step
failed and a *Try again* button.

---

## 3. Outbound: Fyers API

All calls go through `FyersService`, which throttles them (see ARCHITECTURE §4.5), applies a 15 s
timeout, retries `GET` on 502/503/504, and logs in again once if the token is rejected.

### 3.1 Login (TOTP, no browser) — `fyers_service.generate_access_token`

| Step | Request | Body | Field the app reads |
|---|---|---|---|
| 1 | `POST https://api-t2.fyers.in/vagator/v2/send_login_otp_v2` | `{"fy_id": base64(fy_id), "app_id": "2"}` | `request_key` |
| 2 | `POST https://api-t2.fyers.in/vagator/v2/verify_otp` | `{"request_key": "...", "otp": "<6-digit TOTP>"}` | `request_key` |
| 3 | `POST https://api-t2.fyers.in/vagator/v2/verify_pin_v2` | `{"request_key": "...", "identity_type": "pin", "identifier": base64(pin)}` | `data.access_token` (trade token) |
| 4 | `POST https://api-t1.fyers.in/api/v3/token` with `Authorization: Bearer <trade token>` | see below | `Url` → query `auth_code` (or `data.auth`) |
| 5 | `POST https://api-t1.fyers.in/api/v3/validate-authcode` | `{"grant_type": "authorization_code", "appIdHash": sha256("<app_id>:<secret_key>"), "code": "<auth_code>"}` | `access_token` |

Step 4 body:
```json
{
  "fyers_id": "XA12345",
  "app_id": "ABCD1234EF",
  "redirect_uri": "https://trade.fyers.in/api-login/redirect-uri/index.html",
  "appType": "100",
  "code_challenge": "",
  "state": "trade_web",
  "scope": "",
  "nonce": "",
  "response_type": "code",
  "create_cookie": true
}
```

Step 4 response (shape):
```json
{"s": "ok", "code": 308, "Url": "https://trade.fyers.in/api-login/redirect-uri/index.html?s=ok&code=200&auth_code=eyJ0eXAi...&state=trade_web"}
```

Step 5 response (shape):
```json
{"s": "ok", "code": 200, "message": "", "access_token": "eyJ0eXAiOiJKV1Qi...", "refresh_token": "..."}
```

Any failed step raises `FyersAuthError("<step>: <Fyers message> (check <field>)")`, which surfaces
as a 502 page / JSON. The TOTP is generated so it never expires mid-request (if fewer than 5 s are
left in the 30 s window, the app waits for the next one).

### 3.2 Data and account calls (fyers-apiv3 SDK)

Every request carries `Authorization: <app_id>:<access_token>` and `version: 3`.

| SDK method | HTTP request | Used by | Budget |
|---|---|---|---|
| `get_profile()` | `GET https://api-t1.fyers.in/api/v3/profile` | `/`, `/api/profile`, token check | user |
| `funds()` | `GET https://api-t1.fyers.in/api/v3/funds` | `/`, `/api/funds` | user |
| `holdings()` | `GET https://api-t1.fyers.in/api/v3/holdings` | `/`, `/api/holdings` | user |
| `positions()` | `GET https://api-t1.fyers.in/api/v3/positions` | `/`, `/api/positions` | user |
| `quotes({"symbols": "A,B,..."})` | `GET https://api-t1.fyers.in/data/quotes?symbols=...` (≤ 50 symbols) | index card, scanner, swing, history exits, open-series prices | data |
| `history({...})` | `GET https://api-t1.fyers.in/data/history?symbol=…&resolution=…&date_format=1&range_from=YYYY-MM-DD&range_to=YYYY-MM-DD&cont_flag=1` | daily ranges (`D`), 5-minute candles (`5`), 1-minute back-fill (`1`), trading calendar | data |
| `optionchain({...})` | `GET https://api-t1.fyers.in/data/options-chain-v3?symbol=…&strikecount=50&timestamp=` | index card, history day-one capture | data |

**Quotes response** (fields the app reads: `n`, `s`, `v.lp`, `v.ch`, `v.chp`, `v.open_price`,
`v.high_price`, `v.low_price`, `v.prev_close_price`):
```json
{
  "s": "ok",
  "code": 200,
  "d": [
    {"n": "NSE:NIFTY50-INDEX", "s": "ok", "v": {
      "ch": 152.35, "chp": 0.63, "lp": 24310.5, "open_price": 24180.0, "high_price": 24342.1,
      "low_price": 24150.25, "prev_close_price": 24158.15, "short_name": "NIFTY50-INDEX"}}
  ]
}
```

**History response** — `candles` are `[epoch_start, open, high, low, close, volume]` (values
illustrative; indices report volume 0):
```json
{"s": "ok", "candles": [[1796183100, 26032.95, 26061.4, 26020.1, 26055.6, 0], [1796183400, 26055.6, 26090.2, 26050.0, 26088.75, 0]]}
```
`"s": "no_data"` with an empty list is treated as "no candles" (holiday, not started yet).

**Option chain response** — first row is the underlying (`option_type: ""`), then one row per strike
and side; `expiryData[0]` is the nearest expiry (`expiry_flag`: `W` weekly, `M` monthly):
```json
{
  "s": "ok",
  "code": 200,
  "data": {
    "callOi": 120000000.0,
    "putOi": 108000000.0,
    "expiryData": [
      {"date": "01-12-2026", "expiry": "1796119800", "expiry_flag": "W"},
      {"date": "08-12-2026", "expiry": "1796724600", "expiry_flag": "W"}
    ],
    "optionsChain": [
      {"symbol": "NSE:NIFTY50-INDEX", "option_type": "", "strike_price": -1, "ltp": 25607.2},
      {"symbol": "NSE:NIFTY26D0125450PE", "option_type": "PE", "strike_price": 25450,
       "ltp": 89.7, "oi": 2348710, "oich": 122130, "oichp": 5.49, "prev_oi": 2226580, "volume": 109776680},
      {"symbol": "NSE:NIFTY26D0125450CE", "option_type": "CE", "strike_price": 25450,
       "ltp": 225, "oi": 420030, "oich": 171340, "oichp": 68.9, "prev_oi": 248690, "volume": 5049655}
    ],
    "indiavixData": {"ltp": 12.3}
  }
}
```

**Errors.** Fyers returns `{"s": "error", "code": <n>, "message": "..."}`. The app adds its own
codes: `-1` network/timeout, `-429` local rate-limit wait (`"local_limit": true`) or Fyers rate limit.

---

## 4. Outbound: Telegram Bot API

One method is used: `sendMessage`.

**Request**
```http
POST https://api.telegram.org/bot<bot_token>/sendMessage
Content-Type: application/json

{
  "chat_id": "987654321",
  "text": "🟢 <b>NIFTY 50 crossed above Day H5</b>\nCandle 09:20–09:25 · Wed 02 Dec\nClose <b>26,120.00</b> · H5 26,100.00 (+20.00)",
  "parse_mode": "HTML",
  "disable_web_page_preview": true
}
```

Message text by case:

```
🟢 NIFTY 50 crossed above Day H5            🔴 BANK NIFTY crossed below Day L5
Candle 10:55–11:00 · Wed 02 Dec              Candle 09:20–09:25 · Wed 02 Dec
Close 25,878.75 · H5 25,858.84 (+19.91)      Close 59,650.00 · L5 59,700.00 (-50.00)
Also closed above H10                        Found late at 09:28 - the app wasn't running when this candle closed
```

**Response (success)**
```json
{"ok": true, "result": {"message_id": 42, "chat": {"id": 987654321}, "date": 1796183109, "text": "..."}}
```

**Response (error)** — the app shows `Telegram: <description>`:
```json
{"ok": false, "error_code": 400, "description": "Bad Request: chat not found"}
```

Timeout 10 s. Queued alerts retry after 5, 15, 30, 60, 120, 240 s; `Unauthorized` and `chat not
found` stop retrying immediately; alerts more than 15 minutes old are dropped.

---

## 5. Outbound: NSE constituent lists

**Request**
```http
GET https://nsearchives.nseindia.com/content/indices/ind_nifty200list.csv
GET https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv
User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) TradeWeb/1.0
Accept: text/csv,*/*
```

**Response** — CSV; the app reads `Company Name`, `Industry`, `Symbol`, `Series`:
```csv
Company Name,Industry,Symbol,Series,ISIN Code
Mahindra & Mahindra Ltd.,Automobile and Auto Components,M&M,EQ,INE101A01026
```

Downloaded at most once a week (timeout 20 s). The new file replaces `data/<index>.csv` only if it has
at least 150 (Nifty 200) / 400 (Nifty 500) valid rows; otherwise the previous copy, or the bundled
Nifty 200 list, is used. Symbols become Fyers symbols as `NSE:<SYMBOL>-<SERIES>` (e.g. `NSE:M&M-EQ`).
