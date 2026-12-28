"""
Daily report generator.

Pulls together everything into one end-of-day report:
  1. Account snapshot — equity, cash, buying power, today's P&L
  2. Your positions — with unrealized P&L and ROI
  3. Market overview — SPY / QQQ technical posture
  4. Your watchlist — signal score + reasoning for each name
  5. S&P 500 scan — top bullish and bearish names today
  6. Headlines — recent news on your positions & top watchlist names

Output is a dated Markdown file plus a short console summary. No trades are
placed here — this is pure research/intelligence.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from .broker import Broker
from .universe import (
    PROJECT_ROOT, load_watchlist, get_sp500, download_history, get_recent_news,
)
from .signals import score_many, compute_signal, Signal

REPORTS_DIR = PROJECT_ROOT / "reports"
REPORTS_DIR.mkdir(exist_ok=True)

MARKET_PROXIES = ["SPY", "QQQ", "IWM"]


def _signal_table(signals: list[Signal]) -> str:
    if not signals:
        return "_No data available._\n"
    header = ("| Ticker | Price | Score | Signal | RSI | 1mo % | 3mo % | "
              "vs 50d | vs 200d | 52wk | Vol |\n"
              "|---|---|---|---|---|---|---|---|---|---|---|\n")
    rows = ""
    for s in signals:
        rows += (f"| {s.ticker} | ${s.price:,.2f} | {s.score:.0f} | {s.label} | "
                 f"{s.rsi:.0f} | {s.ret_1m:+.1f} | {s.ret_3m:+.1f} | "
                 f"{s.vs_sma50:+.1f}% | {s.vs_sma200:+.1f}% | "
                 f"{s.pct_52w:.0f} | {s.vol_ratio:.1f}x |\n")
    return header + rows


def build_report() -> tuple[str, Path]:
    """Generate the report. Returns (markdown_text, saved_path)."""
    today = dt.date.today()
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    lines: list[str] = []

    def w(s: str = "") -> None:
        lines.append(s)

    w(f"# Day Trade Agent — Daily Report")
    w(f"_{today.strftime('%A, %B %d, %Y')} · generated {now}_")
    w()

    # ---------------------------------------------------------- 1. Account
    broker = Broker()
    acct = broker.get_account()
    pl_word = "up" if acct.day_pl >= 0 else "down"
    w("## 1. Account snapshot")
    w()
    w(f"- **Equity:** ${acct.equity:,.2f}")
    w(f"- **Today's P&L:** ${acct.day_pl:,.2f} ({acct.day_pl_pct:+.2f}%) — {pl_word} on the day")
    w(f"- **Cash:** ${acct.cash:,.2f}  ·  **Buying power:** ${acct.buying_power:,.2f}")
    w(f"- **Day trades used (rolling 5d):** {acct.daytrade_count}  ·  "
      f"**PDT flagged:** {acct.pattern_day_trader}")
    w()

    # -------------------------------------------------------- 2. Positions
    positions = broker.get_positions()
    w("## 2. Your positions")
    w()
    if not positions:
        w("_No open positions._")
    else:
        w("| Symbol | Qty | Avg entry | Current | Mkt value | Unreal. P&L | ROI |")
        w("|---|---|---|---|---|---|---|")
        total_pl = 0.0
        for p in positions:
            pl = p.get("unrealized_pl") or 0.0
            roi = (p.get("unrealized_plpc") or 0.0) * 100
            total_pl += pl
            w(f"| {p['symbol']} | {p['qty']:g} | ${p['avg_entry_price']:,.2f} | "
              f"${(p['current_price'] or 0):,.2f} | ${(p['market_value'] or 0):,.2f} | "
              f"${pl:,.2f} | {roi:+.1f}% |")
        w(f"\n**Total unrealized P&L:** ${total_pl:,.2f}")
    w()

    # --------------------------------------------------- 3. Market overview
    w("## 3. Market overview")
    w()
    try:
        mkt_hist = download_history(MARKET_PROXIES, period="1y")
        mkt_sigs = [compute_signal(t, mkt_hist[t]) for t in MARKET_PROXIES if t in mkt_hist]
        mkt_sigs = [s for s in mkt_sigs if s]
        if mkt_sigs:
            w(_signal_table(mkt_sigs))
            spy = next((s for s in mkt_sigs if s.ticker == "SPY"), None)
            if spy:
                tone = ("risk-on" if spy.label == "Bullish"
                        else "risk-off" if spy.label == "Bearish" else "mixed")
                w(f"\nOverall market tone (via SPY): **{spy.label}** — {tone}.")
        else:
            w("_Market data unavailable._")
    except Exception as e:
        w(f"_Market overview unavailable: {e}_")
    w()

    # ------------------------------------------------------ 4. Watchlist
    watchlist = load_watchlist()
    w("## 4. Your watchlist")
    w()
    watch_sigs: list[Signal] = []
    if watchlist:
        try:
            wl_hist = download_history(watchlist, period="1y")
            watch_sigs = score_many(wl_hist)
            w(_signal_table(watch_sigs))
            # Reasoning for the most notable names (top 3 + bottom 2)
            notable = watch_sigs[:3] + watch_sigs[-2:] if len(watch_sigs) > 4 else watch_sigs
            seen = set()
            w("\n**Why these scores:**")
            for s in notable:
                if s.ticker in seen:
                    continue
                seen.add(s.ticker)
                reason = "; ".join(s.reasons) if s.reasons else "Mostly neutral technicals"
                w(f"- **{s.ticker}** ({s.label}, {s.score:.0f}): {reason}")
        except Exception as e:
            w(f"_Watchlist data unavailable: {e}_")
    else:
        w("_Watchlist is empty — add tickers to watchlist.txt._")
    w()

    # --------------------------------------------------- 5. S&P 500 scan
    w("## 5. S&P 500 scan — today's extremes")
    w()
    try:
        sp500 = get_sp500()
        if sp500:
            sp_hist = download_history(sp500, period="1y")
            sp_sigs = score_many(sp_hist)
            top = sp_sigs[:10]
            bottom = sp_sigs[-10:][::-1]
            w(f"_Scanned {len(sp_sigs)} of {len(sp500)} S&P 500 names with sufficient data._")
            w("\n### Most bullish")
            w(_signal_table(top))
            w("\n### Most bearish")
            w(_signal_table(bottom))
        else:
            w("_S&P 500 list unavailable._")
    except Exception as e:
        w(f"_S&P 500 scan unavailable: {e}_")
    w()

    # ------------------------------------------------------- 6. Headlines
    w("## 6. Headlines on your names")
    w()
    news_tickers = [p["symbol"] for p in positions] + [s.ticker for s in watch_sigs[:5]]
    news_tickers = list(dict.fromkeys(news_tickers))[:8]
    any_news = False
    for t in news_tickers:
        items = get_recent_news(t, limit=2)
        if items:
            any_news = True
            w(f"**{t}**")
            for it in items:
                src = f" — _{it['publisher']}_" if it["publisher"] else ""
                w(f"- {it['title']}{src}")
            w()
    if not any_news:
        w("_No recent headlines retrieved._")
    w()

    # --------------------------------------------------------- Disclaimer
    w("---")
    w("_This report is automated technical analysis for research only. It is not "
      "investment advice, and signals are not predictions. Every trade and its "
      "risk is your responsibility._")

    text = "\n".join(lines)
    path = REPORTS_DIR / f"{today.isoformat()}_daily_report.md"
    path.write_text(text)
    return text, path


def console_summary(acct_day_pl: float, path: Path) -> str:
    return (f"Report saved to {path}\n"
            f"Today's P&L: ${acct_day_pl:,.2f}")
