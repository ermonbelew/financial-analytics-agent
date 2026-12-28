"""
Universe & market-data module.

Responsibilities:
  - Load the watchlist (from watchlist.txt).
  - Fetch the current S&P 500 constituents (cached daily).
  - Download daily price history for a set of tickers via yfinance.

yfinance is free and needs no API key, but is unofficial and occasionally
flaky — every network call here is defensive and degrades gracefully.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from pathlib import Path
from typing import Iterable

import pandas as pd

try:
    import yfinance as yf
    # yfinance is chatty on failed tickers — quiet it; we handle errors ourselves.
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
except ImportError:  # pragma: no cover - surfaced to user at runtime
    yf = None

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WATCHLIST_PATH = PROJECT_ROOT / "watchlist.txt"
CATALYST_WATCHLIST_PATH = PROJECT_ROOT / "watchlist_catalyst.txt"
CACHE_DIR = PROJECT_ROOT / "data"
CACHE_DIR.mkdir(exist_ok=True)
SP500_CACHE = CACHE_DIR / "sp500.json"
SP400_CACHE = CACHE_DIR / "sp400.json"
SP600_CACHE = CACHE_DIR / "sp600.json"

SP500_WIKI_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
SP400_WIKI_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_400_companies"
SP600_WIKI_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_600_companies"


def load_watchlist(path: Path = WATCHLIST_PATH) -> list[str]:
    """Read tickers from watchlist.txt, ignoring blanks and # comments."""
    if not path.exists():
        return []
    tickers: list[str] = []
    for line in path.read_text().splitlines():
        s = line.strip().upper()
        if not s or s.startswith("#"):
            continue
        tickers.append(_normalize(s))
    # de-dupe, preserve order
    seen, out = set(), []
    for t in tickers:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def _normalize(ticker: str) -> str:
    """yfinance uses '-' where exchanges use '.' (e.g. BRK.B -> BRK-B)."""
    return ticker.replace(".", "-").strip()


def _get_index(url: str, cache: Path, name: str, use_cache: bool = True) -> list[str]:
    """
    Fetch an index constituent list from Wikipedia. Cached for the day to avoid
    hammering Wikipedia. Falls back to the cache if the live fetch fails.
    """
    if use_cache and cache.exists():
        try:
            payload = json.loads(cache.read_text())
            if payload.get("date") == dt.date.today().isoformat():
                return payload["tickers"]
        except Exception:
            pass

    try:
        import io
        import requests

        headers = {
            "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/124.0 Safari/537.36")
        }
        resp = requests.get(url, headers=headers, timeout=20)
        resp.raise_for_status()
        tables = pd.read_html(io.StringIO(resp.text))
        # Find the table that has a 'Symbol' column (layout-robust).
        df = next((t for t in tables if "Symbol" in t.columns), tables[0])
        tickers = [_normalize(str(s)) for s in df["Symbol"].tolist()]
        cache.write_text(json.dumps(
            {"date": dt.date.today().isoformat(), "tickers": tickers}))
        return tickers
    except Exception as e:
        if cache.exists():
            print(f"[warn] {name} live fetch failed ({e}); using cached list.")
            return json.loads(cache.read_text())["tickers"]
        print(f"[warn] Could not fetch {name} list: {e}")
        return []


def get_sp500(use_cache: bool = True) -> list[str]:
    """Current S&P 500 (large-cap) tickers."""
    return _get_index(SP500_WIKI_URL, SP500_CACHE, "S&P 500", use_cache)


def get_sp400(use_cache: bool = True) -> list[str]:
    """Current S&P 400 (mid-cap) tickers — core of the growth universe."""
    return _get_index(SP400_WIKI_URL, SP400_CACHE, "S&P 400", use_cache)


def get_sp600(use_cache: bool = True) -> list[str]:
    """Current S&P 600 (small-cap) tickers — core of the growth universe.

    S&P 600 membership requires positive earnings, which screens out most of
    the distressed/pump-and-dump tier while keeping the higher-volatility
    small caps the strategy wants.
    """
    return _get_index(SP600_WIKI_URL, SP600_CACHE, "S&P 600", use_cache)


def load_catalyst_watchlist(path: Path = CATALYST_WATCHLIST_PATH) -> list[str]:
    """Curated low-priced catalyst names (drones/defense/space/nuclear/quantum
    etc.). Same format as watchlist.txt. Names outside the tradeable price band
    are harmlessly filtered at decision time, so this list can be generous."""
    return load_watchlist(path)


# Yahoo predefined screeners that surface names moving on NEWS today — the
# ONDS-type plays (Ermon 2026-07-22: catalyst mandate). Index membership is not
# required, which is exactly the point: catalyst movers usually aren't in any
# S&P index. Every call is defensive; a failed screen contributes nothing.
_CATALYST_SCREENS = ("day_gainers", "most_actives", "small_cap_gainers",
                     "aggressive_small_caps")


def get_catalyst_movers(limit_per_screen: int = 50) -> list[str]:
    """
    Discover today's movers from Yahoo's predefined screeners. Returns raw
    tickers (unfiltered — price/liquidity guards apply downstream in strategy).
    Never raises; returns [] if yfinance or the screener API is unavailable.
    """
    if yf is None:
        return []
    out: list[str] = []
    for scr in _CATALYST_SCREENS:
        quotes = []
        try:  # yfinance >= 0.2.5x
            resp = yf.screen(scr, count=limit_per_screen)
            quotes = (resp or {}).get("quotes", [])
        except Exception:
            try:  # older yfinance Screener class
                s = yf.Screener()
                s.set_predefined_body(scr)
                quotes = (s.response or {}).get("quotes", [])
            except Exception:
                continue
        for q in quotes:
            sym = _normalize(str(q.get("symbol", "")))
            # Skip non-US-equity noise (units/warrants/OTC often carry . or =)
            if sym and sym.isalpha() and len(sym) <= 5:
                out.append(sym)
    seen, dedup = set(), []
    for t in out:
        if t not in seen:
            seen.add(t)
            dedup.append(t)
    return dedup


def get_growth_universe(use_cache: bool = True) -> list[str]:
    """
    Full scan universe. Catalyst tier FIRST (Ermon 2026-07-22): curated
    catalyst watchlist + today's screener movers lead, so low-priced
    news-driven names win ties against index constituents. Then the curated
    momentum watchlist, small caps, mid caps, large caps.
    De-duped, order-preserving.
    """
    combined = (load_catalyst_watchlist() + get_catalyst_movers()
                + load_watchlist() + get_sp600(use_cache)
                + get_sp400(use_cache) + get_sp500(use_cache))
    seen, out = set(), []
    for t in combined:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def _download_chunk(chunk: list[str], period: str) -> dict[str, pd.DataFrame]:
    """Download one small batch. Returns {ticker: df} for those that succeeded."""
    out: dict[str, pd.DataFrame] = {}
    try:
        raw = yf.download(
            tickers=chunk,
            period=period,
            interval="1d",
            group_by="ticker",
            auto_adjust=True,
            threads=False,      # avoid spawning hundreds of OS threads
            progress=False,
        )
    except Exception:
        return out

    if raw is None or len(raw) == 0:
        return out

    if len(chunk) == 1:
        t = chunk[0]
        try:
            df = raw.dropna()
            if not df.empty:
                out[t] = df
        except Exception:
            pass
        return out

    for t in chunk:
        try:
            df = raw[t].dropna()
            if not df.empty:
                out[t] = df
        except (KeyError, TypeError):
            continue
    return out


def download_history(tickers: Iterable[str], period: str = "1y",
                     chunk_size: int = 40) -> dict[str, pd.DataFrame]:
    """
    Download daily OHLCV history for many tickers in SMALL BATCHES.

    Downloading all ~500 S&P names at once exhausts OS threads/DNS on some
    machines, so we chunk into groups of `chunk_size` and merge results.
    Missing/failed tickers are simply omitted (never raises for a bad ticker).
    """
    if yf is None:
        raise RuntimeError("yfinance is not installed. Run: pip install -r requirements.txt")

    tickers = list(dict.fromkeys(t for t in tickers if t))  # de-dupe, drop empties
    if not tickers:
        return {}

    out: dict[str, pd.DataFrame] = {}
    chunks = [tickers[i:i + chunk_size] for i in range(0, len(tickers), chunk_size)]
    for idx, chunk in enumerate(chunks):
        got = _download_chunk(chunk, period)
        # one quick retry for any that failed in this chunk
        missing = [t for t in chunk if t not in got]
        if missing:
            time.sleep(0.5)
            got.update(_download_chunk(missing, period))
        out.update(got)
        if len(chunks) > 1:
            print(f"  ...scanned {min((idx + 1) * chunk_size, len(tickers))}/"
                  f"{len(tickers)} ({len(out)} with data)", end="\r")
    if len(chunks) > 1:
        print()  # newline after progress
    return out


def get_recent_news(ticker: str, limit: int = 3) -> list[dict]:
    """Best-effort recent headlines for a ticker via yfinance. Never raises."""
    if yf is None:
        return []
    try:
        items = yf.Ticker(ticker).news or []
    except Exception:
        return []
    out = []
    for it in items[:limit]:
        # yfinance news schema has shifted over versions; handle both shapes.
        content = it.get("content", it)
        title = content.get("title") or it.get("title")
        pub = content.get("provider", {}).get("displayName") if isinstance(
            content.get("provider"), dict) else it.get("publisher")
        link = (content.get("canonicalUrl", {}) or {}).get("url") if isinstance(
            content.get("canonicalUrl"), dict) else it.get("link")
        if title:
            out.append({"title": title, "publisher": pub or "", "link": link or ""})
    return out
