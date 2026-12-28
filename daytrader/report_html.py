"""
Visual HTML one-pager report.

Produces a single self-contained .html file (inline CSS, no external assets) so
it renders anywhere — browser, in-app, or email. Includes:
  - a 2-3 sentence plain-English daily summary
  - colored stat cards (equity, day P&L, cash, buying power)
  - an inline SVG equity curve
  - your positions with colored ROI
  - market overview (SPY / QQQ / IWM)
  - watchlist scored with colored bar charts + reasoning
  - top bullish / bearish S&P 500 names
  - recent headlines

No trades are placed here.
"""

from __future__ import annotations

import datetime as dt
import html
from pathlib import Path

from .broker import Broker
from .universe import (
    PROJECT_ROOT, load_watchlist, get_sp500, download_history, get_recent_news,
)
from .signals import score_many, compute_signal, Signal
from .tradelog import todays_trades

REPORTS_DIR = PROJECT_ROOT / "reports"
REPORTS_DIR.mkdir(exist_ok=True)
MARKET_PROXIES = ["SPY", "QQQ", "IWM"]

# ---- palette ----
POS = "#16a34a"      # green
NEG = "#dc2626"      # red
NEUTRAL = "#64748b"  # slate
ACCENT = "#2563eb"   # blue
INK = "#0f172a"
MUTED = "#64748b"
CARD = "#ffffff"
BG = "#f1f5f9"


def _color_for(label: str) -> str:
    return {"Bullish": POS, "Bearish": NEG}.get(label, NEUTRAL)


def _money(x: float) -> str:
    return f"${x:,.2f}"


def _signed(x: float, money: bool = False, pct: bool = False) -> str:
    sign = "+" if x >= 0 else "-"
    if money:
        return f"{sign}${abs(x):,.2f}"   # e.g. +$340.00 / -$60.00
    if pct:
        return f"{sign}{abs(x):.2f}%"
    return f"{sign}{abs(x):.1f}"


# --------------------------------------------------------------- summary text
def make_summary(acct, spy: Signal | None, watch: list[Signal]) -> str:
    parts = []
    if spy is not None:
        tone = {"Bullish": "leaning bullish", "Bearish": "under pressure"}.get(
            spy.label, "mixed")
        parts.append(f"The broad market is {tone} today, with SPY "
                     f"{'in an uptrend' if spy.label == 'Bullish' else 'showing weakness' if spy.label == 'Bearish' else 'roughly flat'} "
                     f"(score {spy.score:.0f}/100).")
    direction = "up" if acct.day_pl >= 0 else "down"
    parts.append(f"Your paper account is {direction} "
                 f"{_signed(acct.day_pl, money=True)} ({_signed(acct.day_pl_pct, pct=True)}) "
                 f"on the day, sitting at {_money(acct.equity)} equity.")
    if watch:
        bull = [s for s in watch if s.label == "Bullish"]
        bear = [s for s in watch if s.label == "Bearish"]
        lead = watch[0].ticker if watch else ""
        weak = watch[-1].ticker if watch else ""
        parts.append(f"Across your watchlist, {len(bull)} name(s) look bullish "
                     f"(led by {lead}) and {len(bear)} look weak"
                     f"{f' (notably {weak})' if bear else ''}.")
    return " ".join(parts)


def build_text_summary(acct, positions: list[dict], spy: Signal | None,
                       watch: list[Signal], today) -> str:
    """
    A lean, human-readable recap for the daily text. Reads like a person wrote
    it. Gets richer once there are real positions to talk about.
    """
    L: list[str] = [f"📈 Day Trade Agent — {today.strftime('%b %d')}", ""]

    # --- the day in plain language ---
    if acct.day_pl > 0:
        L.append(f"Good day — up {_money(abs(acct.day_pl))} "
                 f"({_signed(acct.day_pl_pct, pct=True)}). Equity {_money(acct.equity)}.")
    elif acct.day_pl < 0:
        L.append(f"Down day — off {_money(abs(acct.day_pl))} "
                 f"({_signed(acct.day_pl_pct, pct=True)}). Equity {_money(acct.equity)}.")
    else:
        L.append(f"Flat today. Equity {_money(acct.equity)}"
                 f"{' (no open positions yet)' if not positions else ''}.")

    # --- market in plain words ---
    if spy is not None:
        if spy.label == "Bullish":
            L.append(f"Market: healthy 🟢 — S&P 500 trending up ({spy.score:.0f}/100).")
        elif spy.label == "Bearish":
            L.append(f"Market: weak 🔴 — S&P 500 under pressure ({spy.score:.0f}/100).")
        else:
            L.append(f"Market: mixed 🟡 — S&P 500 roughly flat ({spy.score:.0f}/100).")

    # --- holdings recap (only when you actually hold things) ---
    if positions:
        ranked = sorted(positions, key=lambda p: (p.get("unrealized_plpc") or 0), reverse=True)
        best = ranked[0]
        worst = ranked[-1]

        def line(p, tag):
            sym = p["symbol"]
            tot_pl = p.get("unrealized_pl") or 0.0
            tot_pct = (p.get("unrealized_plpc") or 0.0) * 100
            day = p.get("intraday_pl")
            day_txt = ""
            if day is not None:
                day_pct = (p.get("intraday_plpc") or 0.0) * 100
                day_txt = f" ({_signed(day, money=True)} today)"
            return (f"{tag}: {sym} {_signed(tot_pl, money=True)} "
                    f"({_signed(tot_pct, pct=True)} since entry){day_txt}.")

        L.append("")
        L.append(line(best, "Best"))
        if worst is not best:
            L.append(line(worst, "Laggard"))
    elif watch:
        # No positions yet — highlight the strongest/weakest setups instead.
        top = watch[0]
        weak = watch[-1]
        L.append("")
        L.append(f"Top setup: {top.ticker} ({top.score:.0f}/100, "
                 f"{_signed(top.ret_1m, pct=True)} past month).")
        if weak is not top and weak.label == "Bearish":
            L.append(f"Weakest: {weak.ticker} ({_signed(weak.ret_1m, pct=True)} past month).")

    L.append("")
    L.append("Full report saved on your Mac.")
    return "\n".join(L)


# ----------------------------------------------------------------- SVG chart
def svg_equity_curve(equity: list[float], width: int = 720, height: int = 180) -> str:
    if not equity or len(equity) < 2:
        return ('<div style="color:#64748b;padding:24px 0;text-align:center">'
                'Equity curve will appear once there is account history.</div>')
    lo, hi = min(equity), max(equity)
    rng = (hi - lo) or 1.0
    pad = 8
    n = len(equity)
    xs = [pad + i * (width - 2 * pad) / (n - 1) for i in range(n)]
    ys = [height - pad - (e - lo) / rng * (height - 2 * pad) for e in equity]
    pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in zip(xs, ys))
    up = equity[-1] >= equity[0]
    stroke = POS if up else NEG
    fill = "rgba(22,163,74,0.12)" if up else "rgba(220,38,38,0.12)"
    area = f"{pad},{height-pad} " + pts + f" {xs[-1]:.1f},{height-pad}"
    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" '
        f'preserveAspectRatio="none" style="display:block">'
        f'<polygon points="{area}" fill="{fill}" />'
        f'<polyline points="{pts}" fill="none" stroke="{stroke}" '
        f'stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" />'
        f'</svg>'
    )


def score_bar(score: float, label: str) -> str:
    color = _color_for(label)
    pct = max(2, min(100, score))
    return (
        f'<div style="background:#e2e8f0;border-radius:6px;height:18px;'
        f'width:120px;display:inline-block;vertical-align:middle;overflow:hidden">'
        f'<div style="background:{color};height:100%;width:{pct:.0f}%"></div></div>'
    )


def _badge(label: str) -> str:
    color = _color_for(label)
    return (f'<span style="background:{color};color:#fff;padding:2px 8px;'
            f'border-radius:999px;font-size:11px;font-weight:600">{label}</span>')


def _sig_rows(signals: list[Signal], show_bar: bool = True) -> str:
    rows = ""
    for s in signals:
        roi_c = POS if s.ret_1m >= 0 else NEG
        bar = score_bar(s.score, s.label) + "&nbsp;" if show_bar else ""
        rows += (
            f'<tr>'
            f'<td style="font-weight:600">{s.ticker}</td>'
            f'<td>${s.price:,.2f}</td>'
            f'<td>{bar}<b>{s.score:.0f}</b></td>'
            f'<td>{_badge(s.label)}</td>'
            f'<td>{s.rsi:.0f}</td>'
            f'<td style="color:{roi_c}">{_signed(s.ret_1m)}%</td>'
            f'<td>{s.pct_52w:.0f}</td>'
            f'</tr>'
        )
    return rows


def _table(signals: list[Signal], show_bar: bool = True) -> str:
    if not signals:
        return '<p style="color:#64748b">No data available.</p>'
    return (
        '<table style="width:100%;border-collapse:collapse;font-size:13px">'
        '<thead><tr style="text-align:left;color:#64748b;font-size:11px;'
        'text-transform:uppercase;letter-spacing:.04em">'
        '<th style="padding:6px 8px">Ticker</th><th>Price</th><th>Score</th>'
        '<th>Signal</th><th>RSI</th><th>1mo</th><th>52wk</th></tr></thead>'
        f'<tbody>{_sig_rows(signals, show_bar)}</tbody></table>'
    )


def _card(title: str, value: str, sub: str = "", color: str = INK) -> str:
    sub_html = f'<div style="color:{MUTED};font-size:12px;margin-top:2px">{sub}</div>' if sub else ""
    return (
        f'<div style="background:{CARD};border-radius:12px;padding:16px 18px;'
        f'box-shadow:0 1px 3px rgba(0,0,0,.08);flex:1;min-width:150px">'
        f'<div style="color:{MUTED};font-size:12px;text-transform:uppercase;'
        f'letter-spacing:.04em">{title}</div>'
        f'<div style="font-size:24px;font-weight:700;color:{color};margin-top:4px">{value}</div>'
        f'{sub_html}</div>'
    )


def _section(title: str, body: str) -> str:
    return (
        f'<div style="background:{CARD};border-radius:14px;padding:20px 22px;'
        f'box-shadow:0 1px 3px rgba(0,0,0,.08);margin-bottom:18px">'
        f'<h2 style="margin:0 0 14px;font-size:16px;color:{INK}">{title}</h2>'
        f'{body}</div>'
    )


def build_html_report() -> tuple[str, Path, dict]:
    """Generate the HTML report. Returns (html, saved_path, meta)."""
    today = dt.date.today()
    now = dt.datetime.now().strftime("%b %d, %Y · %H:%M")

    broker = Broker()
    # Capture any positions that closed today (realized P&L) before tallying.
    try:
        from .reconcile import reconcile_closed
        reconcile_closed(broker)
    except Exception:
        pass

    acct = broker.get_account()
    positions = broker.get_positions()
    hist = broker.get_portfolio_history(period="1M", timeframe="1D")

    # market overview
    market_sigs: list[Signal] = []
    try:
        mh = download_history(MARKET_PROXIES, period="1y")
        market_sigs = [compute_signal(t, mh[t]) for t in MARKET_PROXIES if t in mh]
        market_sigs = [s for s in market_sigs if s]
    except Exception:
        pass
    spy = next((s for s in market_sigs if s.ticker == "SPY"), None)

    # watchlist
    watch_sigs: list[Signal] = []
    watchlist = load_watchlist()
    if watchlist:
        try:
            watch_sigs = score_many(download_history(watchlist, period="1y"))
        except Exception:
            pass

    # S&P 500 scan
    sp_sigs: list[Signal] = []
    sp_count = 0
    try:
        sp500 = get_sp500()
        if sp500:
            sp_sigs = score_many(download_history(sp500, period="1y"))
            sp_count = len(sp500)
    except Exception:
        pass

    summary = make_summary(acct, spy, watch_sigs)

    # ---- today's executed trades (from the trade log) ----
    trades = todays_trades()
    opens = [t for t in trades if t.get("event") in ("open", "open_option")]
    trades_rows = ""
    for t in opens:
        if t.get("event") == "open_option":
            what = (f'{t["ticker"]} CALL ${t.get("strike")} exp {t.get("expiration")} '
                    f'(x{t.get("contracts")})')
            risk = f'max loss ${t.get("max_loss", 0):,.0f}'
        else:
            what = f'{t["ticker"]} x{t.get("qty")} @ ${t.get("entry")}'
            risk = (f'stop ${t.get("stop")} / target ${t.get("target")}, '
                    f'risk ${t.get("dollar_risk", 0):,.0f}')
        thesis = html.escape("; ".join(t.get("thesis", [])[:4]))
        trades_rows += (
            f'<div style="padding:8px 0;border-bottom:1px solid #eef2f7">'
            f'<b>{html.escape(what)}</b> '
            f'<span style="color:{MUTED};font-size:12px">· conviction '
            f'{t.get("conviction", 0):.0f} · {risk}</span>'
            f'<div style="color:{MUTED};font-size:12px;margin-top:2px">{thesis}</div></div>'
        )
    if opens:
        trades_body = trades_rows
    else:
        trades_body = ('<p style="color:#64748b">No trades placed today '
                       '(either nothing cleared the filters, trading is off, or a '
                       'risk limit halted activity).</p>')

    # ---- positions CLOSED today (realized) ----
    closes = [t for t in trades if t.get("event") == "close"]
    realized_today = sum(c.get("realized_pl", 0) for c in closes)
    wins_today = sum(1 for c in closes if c.get("win"))
    if closes:
        crows = ""
        for c in sorted(closes, key=lambda x: x.get("realized_pl", 0), reverse=True):
            cc = POS if c.get("win") else NEG
            crows += (f'<div style="padding:6px 0;border-bottom:1px solid #eef2f7">'
                      f'<b>{c.get("ticker")}</b> ({c.get("kind")}) '
                      f'<span style="color:{cc};font-weight:600">'
                      f'{_signed(c.get("realized_pl", 0), money=True)} '
                      f'({c.get("R", 0):+.2f}R)</span></div>')
        closed_body = (
            f'<div style="margin-bottom:8px">Closed {len(closes)} '
            f'({wins_today}W / {len(closes) - wins_today}L) · realized '
            f'<b style="color:{POS if realized_today >= 0 else NEG}">'
            f'{_signed(realized_today, money=True)}</b></div>' + crows)
    else:
        closed_body = '<p style="color:#64748b">No positions closed today.</p>'

    # ---- stat cards ----
    pl_color = POS if acct.day_pl >= 0 else NEG
    cards = (
        _card("Equity", _money(acct.equity)) +
        _card("Today's P&L", _signed(acct.day_pl, money=True),
              _signed(acct.day_pl_pct, pct=True), pl_color) +
        _card("Cash", _money(acct.cash)) +
        _card("Buying Power", _money(acct.buying_power)) +
        _card("Day Trades (5d)", f"{acct.daytrade_count}",
              f"PDT: {'yes' if acct.pattern_day_trader else 'no'}")
    )

    # ---- positions ----
    if positions:
        prows = ""
        total_pl = 0.0
        for p in positions:
            pl = p.get("unrealized_pl") or 0.0
            roi = (p.get("unrealized_plpc") or 0.0) * 100
            total_pl += pl
            c = POS if pl >= 0 else NEG
            prows += (
                f'<tr><td style="font-weight:600">{p["symbol"]}</td>'
                f'<td>{p["qty"]:g}</td><td>${p["avg_entry_price"]:,.2f}</td>'
                f'<td>${(p["current_price"] or 0):,.2f}</td>'
                f'<td>${(p["market_value"] or 0):,.2f}</td>'
                f'<td style="color:{c}">{_signed(pl, money=True)}</td>'
                f'<td style="color:{c}">{_signed(roi, pct=True)}</td></tr>'
            )
        pos_body = (
            '<table style="width:100%;border-collapse:collapse;font-size:13px">'
            '<thead><tr style="text-align:left;color:#64748b;font-size:11px;'
            'text-transform:uppercase"><th style="padding:6px 8px">Symbol</th>'
            '<th>Qty</th><th>Avg</th><th>Current</th><th>Value</th>'
            '<th>Unreal. P&L</th><th>ROI</th></tr></thead>'
            f'<tbody>{prows}</tbody></table>'
            f'<div style="margin-top:10px;font-weight:600">Total unrealized P&L: '
            f'<span style="color:{POS if total_pl>=0 else NEG}">'
            f'{_signed(total_pl, money=True)}</span></div>'
        )
    else:
        pos_body = ('<p style="color:#64748b">No open positions yet. Once the agent '
                    'starts paper trading, your holdings and ROI show here.</p>')

    # ---- market overview cards ----
    mkt_cards = ""
    for s in market_sigs:
        c = _color_for(s.label)
        mkt_cards += _card(s.ticker, f"{s.score:.0f}", s.label, c)
    if not mkt_cards:
        mkt_cards = '<p style="color:#64748b">Market data unavailable.</p>'
    if spy is not None:
        plain = {"Bullish": "the broad market looks healthy and is trending up",
                 "Bearish": "the broad market looks weak / under pressure"}.get(
                     spy.label, "the broad market is roughly flat / mixed")
        mkt_gloss = (f'<p style="color:{MUTED};font-size:12px;margin:0 0 10px">'
                     f'Each name is scored 0–100 on technical health '
                     f'(above 62 = bullish, below 38 = bearish). SPY tracks the '
                     f'S&amp;P 500, so its score reads as the overall market: today '
                     f'<b style="color:{_color_for(spy.label)}">{spy.label} ({spy.score:.0f}/100)</b> '
                     f'— {plain}.</p>')
    else:
        mkt_gloss = ""

    # ---- watchlist reasoning ----
    reasons_html = ""
    notable = (watch_sigs[:3] + watch_sigs[-2:]) if len(watch_sigs) > 4 else watch_sigs
    seen = set()
    for s in notable:
        if s.ticker in seen:
            continue
        seen.add(s.ticker)
        r = "; ".join(s.reasons) if s.reasons else "Mostly neutral technicals"
        reasons_html += (f'<li style="margin:4px 0"><b>{s.ticker}</b> '
                         f'({s.label}, {s.score:.0f}): {html.escape(r)}</li>')
    watch_body = _table(watch_sigs)
    if reasons_html:
        watch_body += (f'<div style="margin-top:12px"><div style="color:{MUTED};'
                       f'font-size:12px;text-transform:uppercase;margin-bottom:4px">'
                       f'Why these scores</div><ul style="margin:0;padding-left:18px;'
                       f'font-size:13px">{reasons_html}</ul></div>')

    # ---- S&P movers ----
    top = sp_sigs[:8]
    bottom = sp_sigs[-8:][::-1] if sp_sigs else []
    sp_body = (
        f'<p style="color:{MUTED};font-size:12px;margin:0 0 10px">Scanned '
        f'{len(sp_sigs)} of {sp_count} S&P 500 names.</p>'
        '<div style="display:flex;gap:18px;flex-wrap:wrap">'
        f'<div style="flex:1;min-width:280px"><h3 style="font-size:13px;color:{POS};'
        f'margin:0 0 6px">Most bullish</h3>{_table(top, show_bar=False)}</div>'
        f'<div style="flex:1;min-width:280px"><h3 style="font-size:13px;color:{NEG};'
        f'margin:0 0 6px">Most bearish</h3>{_table(bottom, show_bar=False)}</div></div>'
    )

    # ---- headlines ----
    news_tickers = [p["symbol"] for p in positions] + [s.ticker for s in watch_sigs[:5]]
    news_tickers = list(dict.fromkeys(news_tickers))[:6]
    news_html = ""
    for t in news_tickers:
        items = get_recent_news(t, limit=2)
        if not items:
            continue
        lis = ""
        for it in items:
            title = html.escape(it["title"])
            pub = html.escape(it["publisher"]) if it["publisher"] else ""
            src = f' — <i>{pub}</i>' if pub else ""
            lis += f'<li style="margin:3px 0">{title}{src}</li>'
        news_html += (f'<div style="margin-bottom:8px"><b>{t}</b>'
                      f'<ul style="margin:2px 0 0;padding-left:18px;font-size:13px">{lis}</ul></div>')
    if not news_html:
        news_html = '<p style="color:#64748b">No recent headlines retrieved.</p>'

    # ---- assemble ----
    equity_series = hist.get("equity", [])
    doc = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Day Trade Agent — {today.isoformat()}</title></head>
<body style="margin:0;background:{BG};font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:{INK}">
<div style="max-width:840px;margin:0 auto;padding:24px 18px">

  <div style="background:linear-gradient(135deg,#0f172a,#1e3a8a);border-radius:16px;
       padding:22px 24px;color:#fff;margin-bottom:18px">
    <div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap">
      <div style="font-size:20px;font-weight:700">📈 Day Trade Agent — Daily Report</div>
      <div style="opacity:.8;font-size:13px">{today.strftime('%A, %B %d, %Y')} · {now}</div>
    </div>
    <div style="margin-top:12px;font-size:15px;line-height:1.5;opacity:.95">{html.escape(summary)}</div>
  </div>

  <div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:18px">{cards}</div>

  {_section("Account equity (last 30 days)", svg_equity_curve(equity_series))}
  {_section("Today's trades", trades_body)}
  {_section("Closed today (realized)", closed_body)}
  {_section("Your positions", pos_body)}
  {_section("Market overview", mkt_gloss + '<div style="display:flex;gap:12px;flex-wrap:wrap">' + mkt_cards + '</div>')}
  {_section("Your watchlist", watch_body)}
  {_section("S&P 500 scan — today's extremes", sp_body)}
  {_section("Headlines on your names", news_html)}

  <div style="color:{MUTED};font-size:11px;line-height:1.5;text-align:center;padding:8px 16px 24px">
    Automated technical analysis for research only — not investment advice, and signals are not
    predictions. Every trade and its risk is your responsibility.
  </div>
</div></body></html>"""

    path = REPORTS_DIR / f"{today.isoformat()}_report.html"
    path.write_text(doc)

    # ---- lean narrative text message ----
    sms = build_text_summary(acct, positions, spy, watch_sigs, today)
    if closes:
        sms = sms.replace(
            "\nFull report saved on your Mac.",
            f"\nClosed today: {len(closes)} ({wins_today}W/{len(closes) - wins_today}L), "
            f"realized {_signed(realized_today, money=True)}.\n\nFull report saved on your Mac.")
    if opens:
        names = []
        for t in opens:
            names.append(f'{t["ticker"]}' + (" (call)" if t.get("event") == "open_option" else ""))
        # insert a trades line just before the closing "Full report" line
        sms = sms.replace("\nFull report saved on your Mac.",
                          f"\nTraded today: {', '.join(names)}.\n\nFull report saved on your Mac.")

    meta = {"day_pl": acct.day_pl, "equity": acct.equity, "summary": summary,
            "sms": sms,
            "subject": f"Day Trade Agent — {today.strftime('%b %d')} — "
                       f"{_signed(acct.day_pl, money=True)} ({_signed(acct.day_pl_pct, pct=True)})"}
    return doc, path, meta
