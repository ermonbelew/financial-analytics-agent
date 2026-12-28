"""
Signal scoring engine.

Turns a price-history DataFrame into a set of transparent technical signals and
an overall 0-100 score with a bullish / neutral / bearish label. Every component
is explainable — the report shows *why* a name scored where it did, so you can
judge the logic rather than trust a black box.

Indicators are computed with plain pandas/numpy (no extra TA dependency):
  - Trend:     price vs SMA20 / SMA50 / SMA200, and SMA alignment
  - Momentum:  1-month and 3-month return
  - RSI(14):   overbought / oversold
  - Volume:    today's volume vs 20-day average
  - 52-week:   position within the 1-year range

NOTE: These are momentum/trend signals, not predictions. They describe the
current technical posture of a stock. Treat them as one input, never a guarantee.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd


@dataclass
class Signal:
    ticker: str
    price: float
    score: float                 # 0-100 composite
    label: str                   # "Bullish" | "Neutral" | "Bearish"
    rsi: float
    ret_1m: float                # 1-month % return
    ret_3m: float                # 3-month % return
    vs_sma50: float              # % above/below 50-day SMA
    vs_sma200: float             # % above/below 200-day SMA
    pct_52w: float               # position in 52-wk range (0=low, 100=high)
    vol_ratio: float             # today vol / 20d avg vol
    atr_pct: float = 0.0         # 14-day ATR as % of price (volatility for stops)
    dollar_vol: float = 0.0      # 20d avg dollar volume (liquidity guard)
    reasons: list[str] = field(default_factory=list)

    def as_row(self) -> dict:
        return {
            "Ticker": self.ticker,
            "Price": round(self.price, 2),
            "Score": round(self.score, 1),
            "Signal": self.label,
            "RSI": round(self.rsi, 1),
            "1mo %": round(self.ret_1m, 1),
            "3mo %": round(self.ret_3m, 1),
            "vs 50d %": round(self.vs_sma50, 1),
            "vs 200d %": round(self.vs_sma200, 1),
            "52wk pos": round(self.pct_52w, 0),
            "Vol x avg": round(self.vol_ratio, 2),
        }


def _rsi(close: pd.Series, period: int = 14) -> float:
    delta = close.diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    val = rsi.iloc[-1]
    return float(val) if pd.notna(val) else 50.0


def _pct(a: float, b: float) -> float:
    """Percent difference of a vs b."""
    if b == 0 or pd.isna(b):
        return 0.0
    return (a - b) / b * 100.0


def compute_signal(ticker: str, df: pd.DataFrame) -> Signal | None:
    """
    Compute a Signal from a daily OHLCV DataFrame (needs ~200+ rows ideally).
    Returns None if there isn't enough data.
    """
    if df is None or len(df) < 30:
        return None
    close = df["Close"].astype(float)
    volume = df["Volume"].astype(float)
    price = float(close.iloc[-1])

    sma20 = close.rolling(20).mean().iloc[-1]
    sma50 = close.rolling(50).mean().iloc[-1] if len(close) >= 50 else np.nan
    sma200 = close.rolling(200).mean().iloc[-1] if len(close) >= 200 else np.nan

    rsi = _rsi(close)
    ret_1m = _pct(price, close.iloc[-21]) if len(close) > 21 else 0.0
    ret_3m = _pct(price, close.iloc[-63]) if len(close) > 63 else 0.0
    vs_sma50 = _pct(price, sma50) if pd.notna(sma50) else 0.0
    vs_sma200 = _pct(price, sma200) if pd.notna(sma200) else 0.0

    hi_52 = close.tail(252).max()
    lo_52 = close.tail(252).min()
    pct_52w = (price - lo_52) / (hi_52 - lo_52) * 100.0 if hi_52 > lo_52 else 50.0

    avg_vol = volume.rolling(20).mean().iloc[-1]
    vol_ratio = float(volume.iloc[-1] / avg_vol) if avg_vol and avg_vol > 0 else 1.0
    dollar_vol = float(avg_vol * price) if pd.notna(avg_vol) else 0.0

    # ATR(14) as % of price — used to place volatility-aware stops.
    atr_pct = 0.0
    if {"High", "Low"}.issubset(df.columns) and len(df) >= 15:
        high = df["High"].astype(float)
        low = df["Low"].astype(float)
        prev_close = close.shift(1)
        tr = pd.concat([(high - low),
                        (high - prev_close).abs(),
                        (low - prev_close).abs()], axis=1).max(axis=1)
        atr = tr.rolling(14).mean().iloc[-1]
        if pd.notna(atr) and price > 0:
            atr_pct = float(atr / price * 100.0)

    # ---- Scoring: start neutral at 50, add/subtract with reasons -----------
    score = 50.0
    reasons: list[str] = []

    # Trend alignment (strongest weight)
    if pd.notna(sma50) and pd.notna(sma200):
        if price > sma50 > sma200:
            score += 15; reasons.append("Uptrend: price > 50d > 200d")
        elif price < sma50 < sma200:
            score -= 15; reasons.append("Downtrend: price < 50d < 200d")
    if pd.notna(sma200):
        if price > sma200:
            score += 5
        else:
            score -= 5; reasons.append("Below 200-day average (longer-term weak)")

    # Momentum
    if ret_1m > 5:
        score += 8; reasons.append(f"Strong 1mo momentum (+{ret_1m:.0f}%)")
    elif ret_1m < -5:
        score -= 8; reasons.append(f"Weak 1mo momentum ({ret_1m:.0f}%)")
    if ret_3m > 10:
        score += 6
    elif ret_3m < -10:
        score -= 6

    # RSI — momentum-friendly (Ermon 2026-07-07): in a confirmed breakout
    # (strong 1mo momentum on expanding volume) a hot RSI is strength, not a
    # sell signal, so the overbought penalty is skipped. Otherwise it's a
    # small caution, and oversold is only a small nudge (counter-trend).
    breakout = vol_ratio >= 1.5 and ret_1m > 5
    if rsi >= 70 and not breakout:
        score -= 3; reasons.append(f"Overbought (RSI {rsi:.0f}) — pullback risk")
    elif rsi <= 30:
        score += 3; reasons.append(f"Oversold (RSI {rsi:.0f}) — possible bounce")

    # Volume confirmation (weighted up — high-volume breakouts are the target)
    if vol_ratio >= 1.5 and ret_1m > 0:
        score += 7; reasons.append(f"Volume expansion ({vol_ratio:.1f}x) confirming move")
    elif vol_ratio >= 1.5 and ret_1m < 0:
        score -= 4; reasons.append(f"Heavy selling volume ({vol_ratio:.1f}x)")

    # 52-week position — NO bonus for new highs any more. Journal 2026-08:
    # "near 52-week high" was the single worst-performing entry signal
    # (14% WR, -0.44R avg over 22 trades). Leadership is noted, not rewarded.
    if pct_52w >= 90:
        reasons.append("Near 52-week high (noted; no score bonus — chase-prone)")
    elif pct_52w <= 10:
        score -= 4; reasons.append("Near 52-week low (weakness)")

    # Extension penalty (journal 2026-08): distance above the 20d mean in ATR
    # units is the chase metric — the further extended, the worse the entries
    # performed. Extension is now always a penalty, never neutral.
    if pd.notna(sma20) and atr_pct > 0 and price > 0:
        atr_dollars = price * atr_pct / 100.0
        ext = (price - float(sma20)) / atr_dollars if atr_dollars > 0 else 0.0
        if ext > 2.0:
            score -= 10; reasons.append(
                f"Extended {ext:.1f} ATRs above 20d mean — late-entry risk")
        elif ext > 1.25:
            score -= 5; reasons.append(
                f"Stretched {ext:.1f} ATRs above 20d mean")

    # Volatility — the point of the mandate: a $1k account needs names that
    # actually MOVE. Band widened to 12% for the catalyst mandate (Ermon
    # 2026-07-22): ONDS-type movers routinely carry 6-12% daily ranges and
    # that IS the play. Above 15% gets no bonus — that tier is distress/news
    # chaos, and stops get too wide to size anyway.
    if 2.5 <= atr_pct <= 12.0:
        score += 8; reasons.append(f"High daily range (ATR {atr_pct:.1f}%) — can move")
    elif 12.0 < atr_pct <= 15.0:
        score += 4; reasons.append(f"Very hot range (ATR {atr_pct:.1f}%) — tradeable but wild")
    elif 1.75 <= atr_pct < 2.5:
        score += 4; reasons.append(f"Decent daily range (ATR {atr_pct:.1f}%)")
    elif 0 < atr_pct < 1.25:
        score -= 8; reasons.append(
            f"Too slow (ATR {atr_pct:.1f}%) — moves too small for a small account")

    score = float(max(0.0, min(100.0, score)))
    if score >= 62:
        label = "Bullish"
    elif score <= 38:
        label = "Bearish"
    else:
        label = "Neutral"

    return Signal(
        ticker=ticker, price=price, score=score, label=label, rsi=rsi,
        ret_1m=ret_1m, ret_3m=ret_3m, vs_sma50=vs_sma50, vs_sma200=vs_sma200,
        pct_52w=pct_52w, vol_ratio=vol_ratio, atr_pct=atr_pct,
        dollar_vol=dollar_vol, reasons=reasons,
    )


def score_many(history: dict[str, pd.DataFrame]) -> list[Signal]:
    """Compute signals for many tickers, sorted by score descending."""
    sigs = []
    for ticker, df in history.items():
        try:
            s = compute_signal(ticker, df)
            if s is not None:
                sigs.append(s)
        except Exception:
            continue
    sigs.sort(key=lambda s: s.score, reverse=True)
    return sigs
