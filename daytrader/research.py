"""
Deep-research layer — the "check the earnings, news, and chatter before buying" step.

For a candidate ticker it gathers:
  - Recent NEWS headlines (Finnhub) + a transparent sentiment read of them
  - ANALYST recommendation trend (Finnhub)
  - EARNINGS proximity (yfinance) — so we avoid blind pre-earnings risk
  - SOCIAL buzz (Reddit/WSB via ApeWisdom, free, no key)

Everything is best-effort and degrades gracefully: if a source is down or a key
is missing, that input is simply neutral. Nothing here places trades — it only
produces a ResearchSummary that the decision engine blends into conviction.
"""

from __future__ import annotations

import datetime as dt
import os
from dataclasses import dataclass, field

import requests

from .config import _load_dotenv

FINNHUB = "https://finnhub.io/api/v1"
APEWISDOM_URL = "https://apewisdom.io/api/v1.0/filter/all-stocks/page/1"

# Small, transparent finance lexicon for headline sentiment.
POS_WORDS = {
    "beat", "beats", "surge", "surges", "soar", "soars", "jump", "jumps", "rally",
    "record", "upgrade", "upgraded", "raises", "raise", "tops", "strong", "growth",
    "profit", "wins", "win", "approval", "approved", "bullish", "outperform",
    "buyback", "expands", "boost", "boosts", "gains", "gain", "rebound", "breakthrough",
}
NEG_WORDS = {
    "miss", "misses", "plunge", "plunges", "sink", "sinks", "drop", "drops", "fall",
    "falls", "cut", "cuts", "downgrade", "downgraded", "lawsuit", "probe", "recall",
    "weak", "warning", "warns", "loss", "losses", "bearish", "underperform", "fraud",
    "investigation", "slump", "decline", "declines", "layoffs", "bankruptcy", "halts",
}


@dataclass
class ResearchSummary:
    ticker: str
    headlines: list[str] = field(default_factory=list)
    news_score: float = 0.0        # -1..+1 from headline lexicon
    analyst_score: float = 0.0     # -1..+1 from recommendation trends
    social_score: float = 0.0      # -1..+1 buzz tilt (momentum, not direction)
    social_mentions: int = 0
    earnings_in_days: int | None = None
    earnings_flag: str | None = None   # "imminent" if within window
    notes: list[str] = field(default_factory=list)


def _key() -> str:
    _load_dotenv()
    return os.environ.get("FINNHUB_API_KEY", "").strip()


def _headline_sentiment(headlines: list[str]) -> float:
    if not headlines:
        return 0.0
    pos = neg = 0
    for h in headlines:
        words = {w.strip(".,!?:;'\"()").lower() for w in h.split()}
        pos += len(words & POS_WORDS)
        neg += len(words & NEG_WORDS)
    total = pos + neg
    if total == 0:
        return 0.0
    return max(-1.0, min(1.0, (pos - neg) / total))


def get_company_news(ticker: str, days: int = 7) -> list[str]:
    key = _key()
    if not key:
        return []
    today = dt.date.today()
    frm = (today - dt.timedelta(days=days)).isoformat()
    try:
        r = requests.get(f"{FINNHUB}/company-news",
                         params={"symbol": ticker, "from": frm, "to": today.isoformat(),
                                 "token": key}, timeout=15)
        r.raise_for_status()
        data = r.json()
        return [a.get("headline", "") for a in data if a.get("headline")][:12]
    except Exception:
        return []


def get_analyst_score(ticker: str) -> float:
    key = _key()
    if not key:
        return 0.0
    try:
        r = requests.get(f"{FINNHUB}/stock/recommendation",
                         params={"symbol": ticker, "token": key}, timeout=15)
        r.raise_for_status()
        rows = r.json()
        if not rows:
            return 0.0
        x = rows[0]  # most recent period
        sb, b = x.get("strongBuy", 0), x.get("buy", 0)
        h = x.get("hold", 0)
        s, ss = x.get("sell", 0), x.get("strongSell", 0)
        total = sb + b + h + s + ss
        if total == 0:
            return 0.0
        return max(-1.0, min(1.0, (sb + 0.5 * b - 0.5 * s - ss) / total))
    except Exception:
        return 0.0


def get_earnings_days(ticker: str) -> int | None:
    """Days until next earnings via yfinance. None if unknown."""
    try:
        import yfinance as yf
        cal = yf.Ticker(ticker).calendar
        dates = None
        if isinstance(cal, dict):
            dates = cal.get("Earnings Date")
        if not dates:
            return None
        if not isinstance(dates, (list, tuple)):
            dates = [dates]
        today = dt.date.today()
        future = []
        for d in dates:
            dd = d.date() if hasattr(d, "date") else d
            if isinstance(dd, dt.date) and dd >= today:
                future.append((dd - today).days)
        return min(future) if future else None
    except Exception:
        return None


def get_apewisdom_map() -> dict[str, dict]:
    """Fetch the current Reddit/WSB mentions table once; map ticker -> stats."""
    try:
        r = requests.get(APEWISDOM_URL, timeout=15)
        r.raise_for_status()
        results = r.json().get("results", [])
        out = {}
        for it in results:
            tk = (it.get("ticker") or "").upper()
            if tk:
                out[tk] = it
        return out
    except Exception:
        return {}


def _social_from_ape(ticker: str, ape: dict) -> tuple[float, int]:
    """Buzz tilt from mention momentum. Buzz ~ attention, not direction."""
    row = ape.get(ticker.upper())
    if not row:
        return 0.0, 0
    mentions = int(row.get("mentions", 0) or 0)
    prev = int(row.get("mentions_24h_ago", 0) or 0)
    score = 0.0
    if mentions >= 10 and prev > 0:
        change = (mentions - prev) / prev
        score = max(-0.5, min(0.5, change))  # capped, modest weight
    elif mentions >= 50:
        score = 0.2
    return score, mentions


def research_ticker(ticker: str, ape: dict | None = None,
                    earnings_window: int = 5) -> ResearchSummary:
    ape = ape if ape is not None else get_apewisdom_map()
    summ = ResearchSummary(ticker=ticker)

    summ.headlines = get_company_news(ticker)
    summ.news_score = _headline_sentiment(summ.headlines)
    summ.analyst_score = get_analyst_score(ticker)
    summ.social_score, summ.social_mentions = _social_from_ape(ticker, ape)
    summ.earnings_in_days = get_earnings_days(ticker)

    if summ.earnings_in_days is not None and summ.earnings_in_days <= earnings_window:
        summ.earnings_flag = "imminent"
        summ.notes.append(f"Earnings in {summ.earnings_in_days}d — pre-print risk")
    if summ.news_score:
        summ.notes.append(f"News sentiment {summ.news_score:+.2f} "
                          f"({len(summ.headlines)} headlines)")
    if summ.analyst_score:
        summ.notes.append(f"Analyst tilt {summ.analyst_score:+.2f}")
    if summ.social_mentions:
        summ.notes.append(f"Reddit buzz {summ.social_score:+.2f} "
                          f"({summ.social_mentions} mentions)")
    return summ
