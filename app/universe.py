"""NSE index constituent lists (Nifty 200, Nifty 500).

Uses NSE's official constituents files, downloaded at most once a week into
data/<index>.csv. If the download fails, the last downloaded copy is used, and
for the Nifty 200 the copy bundled with the app (app/data/nifty200.csv).
NSE rebalances the indices twice a year.
"""

from __future__ import annotations

import csv
import io
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path

import requests

log = logging.getLogger(__name__)

NSE_URL = "https://nsearchives.nseindia.com/content/indices/ind_{index}list.csv"
BUNDLED_DIR = Path(__file__).resolve().parent / "data"
BUNDLED = BUNDLED_DIR / "nifty200.csv"
MIN_ROWS = {"nifty200": 150, "nifty500": 400}
REFRESH_EVERY = 7 * 24 * 3600


# NSE industry names are long; these fit a table column (full name in the tooltip).
SHORT_SECTORS = {
    "automobile and auto components": "Auto",
    "capital goods": "Capital Goods",
    "chemicals": "Chemicals",
    "construction": "Construction",
    "construction materials": "Cement & Building",
    "consumer durables": "Cons. Durables",
    "consumer services": "Cons. Services",
    "diversified": "Diversified",
    "fast moving consumer goods": "FMCG",
    "financial services": "Financials",
    "forest materials": "Forest Materials",
    "healthcare": "Healthcare",
    "information technology": "IT",
    "media entertainment & publication": "Media",
    "metals & mining": "Metals & Mining",
    "oil gas & consumable fuels": "Oil & Gas",
    "power": "Power",
    "realty": "Realty",
    "services": "Services",
    "telecommunication": "Telecom",
    "textiles": "Textiles",
}


def short_sector(industry: str) -> str:
    return SHORT_SECTORS.get((industry or "").strip().lower(), industry or "-")


@dataclass(frozen=True)
class Stock:
    symbol: str     # NSE symbol, e.g. M&M
    name: str
    industry: str
    series: str = "EQ"

    @property
    def fyers(self) -> str:
        return f"NSE:{self.symbol}-{self.series or 'EQ'}"


def parse(text: str) -> list[Stock]:
    stocks, seen = [], set()
    for row in csv.DictReader(io.StringIO(text.lstrip("﻿"))):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        sym = row.get("symbol", "").upper()
        series = (row.get("series") or "EQ").upper()
        # NSE files can contain placeholder rows (e.g. "DUMMY..." series/symbols)
        if not sym or sym in seen or sym.startswith("DUMMY") or series.startswith("DUMMY"):
            continue
        seen.add(sym)
        stocks.append(Stock(sym, row.get("company name", sym), row.get("industry", ""), series))
    return stocks


def load(data_dir: Path, download: bool = True, index: str = "nifty200") -> tuple[list[Stock], str]:
    """Return (stocks, source description) for ``index`` ("nifty200" or "nifty500")."""
    cached = data_dir / f"{index}.csv"
    fresh = cached.exists() and time.time() - cached.stat().st_mtime < REFRESH_EVERY
    if download and not fresh:
        try:
            resp = requests.get(NSE_URL.format(index=index), timeout=20, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) TradeWeb/1.0",
                "Accept": "text/csv,*/*"})
            resp.raise_for_status()
            stocks = parse(resp.text)
            if len(stocks) >= MIN_ROWS.get(index, 100):  # sanity check before replacing the cache
                tmp = cached.with_suffix(".tmp")
                tmp.write_text(resp.text, encoding="utf-8")
                os.replace(tmp, cached)
                log.info("Downloaded %s list from NSE (%d stocks)", index, len(stocks))
            else:
                log.warning("NSE %s file looked wrong (%d rows) - keeping previous list", index, len(stocks))
        except requests.RequestException as exc:
            log.warning("Could not download %s list from NSE: %s", index, exc)

    for path in (cached, BUNDLED_DIR / f"{index}.csv"):
        try:
            stocks = parse(path.read_text(encoding="utf-8"))
        except OSError:
            continue
        if stocks:
            if path == cached:
                age = time.strftime("%d %b %Y", time.localtime(path.stat().st_mtime))
                return stocks, f"NSE list of {age}"
            return stocks, "bundled list"
    raise RuntimeError(
        f"No {index} stock list available. NSE's download failed - save "
        f"{NSE_URL.format(index=index)} (or the list from niftyindices.com) as data/{index}.csv")
