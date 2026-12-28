"""
Weekly performance summary.

Answers "how is the agent actually doing?" each week:
  - account equity change for the week ($ and %)
  - benchmark vs the S&P 500 (SPY)
  - trades opened this week (count + list)
  - current open positions, with best/worst and an open-position hit rate

Produces a styled HTML page (reusing the daily report's look) plus a short text
recap. Realized per-trade win-rate/avg-R will sharpen once exit-tracking is added;
for now the equity curve is the truest measure of progress.
"""

from __future__ import annotations

import datetime as dt
import html
from pathlib import Path

from .broker import Broker
from .universe import download_history
from .tradelog import read_trades
from .reconcile import reconcile_closed
from .report_html import (
    _card, _section, _money, _signed, svg_equity_curve,
    REPORTS_DIR, POS, NEG, MUTED, INK, BG, CARD,
)


def _spy_week_pct() -> float | None:
    try:
        h = download_history(["SPY"], period="1mo")
        c = h["SPY"]["Close"]
        if len(c) >= 6:
            return float((c.iloc[-1] / c.iloc[-6] - 1) * 100)
    except Exception:
        pass
    return None


def build_weekly_report() -> tuple[str, Path, dict]:
    today = dt.date.today()
    broker = Broker()
    acct = broker.get_account()
    hist = broker.get_portfolio_history(period="1W", timeframe="1D")
    eq = hist.get("equity", []) or [acct.equity]
    start, end = eq[0], eq[-1]
    wk_pl = end - start
    wk_pct = (wk_pl / start * 100) if start else 0.0
    spy_pct = _spy_week_pct()

    since = today - dt.timedelta(days=7)
    # Make sure any just-closed trades are captured before we tally.
    try:
        reconcile_closed(broker)
    except Exception:
        pass

    all_trades = read_trades(since=since)
    trades = [t for t in all_trades if t.get("event") in ("open", "open_option")]
    n_opt = sum(1 for t in trades if t.get("event") == "open_option")
    n_eq = len(trades) - n_opt

    # ---- realized results (closed trades this week) ----
    closes = [t for t in all_trades if t.get("event") == "close"]
    wins = [c for c in closes if c.get("win")]
    losses = [c for c in closes if not c.get("win")]
    realized = sum(c.get("realized_pl", 0) for c in closes)
    win_rate = (len(wins) / len(closes) * 100) if closes else 0.0
    avg_r = (sum(c.get("R", 0) for c in closes) / len(closes)) if closes else 0.0
    avg_win = (sum(c["realized_pl"] for c in wins) / len(wins)) if wins else 0.0
    avg_loss = (sum(c["realized_pl"] for c in losses) / len(losses)) if losses else 0.0

    positions = broker.get_positions()
    greens = [p for p in positions if (p.get("unrealized_pl") or 0) > 0]
    hit = (len(greens) / len(positions) * 100) if positions else 0.0
    ranked = sorted(positions, key=lambda p: (p.get("unrealized_plpc") or 0), reverse=True)

    # ---- cards ----
    pl_c = POS if wk_pl >= 0 else NEG
    cards = (
        _card("Equity", _money(acct.equity)) +
        _card("This week", _signed(wk_pl, money=True), _signed(wk_pct, pct=True), pl_c) +
        _card("vs S&P 500", _signed(spy_pct, pct=True) if spy_pct is not None else "n/a",
              "S&P weekly", MUTED) +
        _card("Trades opened", str(len(trades)), f"{n_eq} equity · {n_opt} options") +
        _card("Open positions", str(len(positions)), f"{hit:.0f}% in the green")
    )

    # ---- realized results cards + section ----
    if closes:
        rz_c = POS if realized >= 0 else NEG
        realized_cards = (
            _card("Realized P&L", _signed(realized, money=True), f"{len(closes)} closed", rz_c) +
            _card("Win rate", f"{win_rate:.0f}%", f"{len(wins)}W / {len(losses)}L") +
            _card("Avg R", f"{avg_r:+.2f}R", "per closed trade") +
            _card("Avg win / loss", f"{_signed(avg_win, money=True)} / {_signed(avg_loss, money=True)}",
                  "winner vs loser")
        )
        crows = ""
        for c in sorted(closes, key=lambda x: x.get("realized_pl", 0), reverse=True):
            cc = POS if c.get("win") else NEG
            crows += (f'<tr><td style="font-weight:600">{c.get("ticker")}</td>'
                      f'<td>{c.get("kind")}</td>'
                      f'<td style="color:{cc}">{_signed(c.get("realized_pl", 0), money=True)}</td>'
                      f'<td style="color:{cc}">{c.get("R", 0):+.2f}R</td></tr>')
        realized_body = (
            '<div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:14px">'
            + realized_cards + '</div>'
            '<table style="width:100%;border-collapse:collapse;font-size:13px">'
            '<thead><tr style="text-align:left;color:#64748b;font-size:11px">'
            '<th style="padding:6px 8px">Ticker</th><th>Type</th><th>Realized</th><th>R</th>'
            f'</tr></thead><tbody>{crows}</tbody></table>')
    else:
        realized_body = ('<p style="color:#64748b">No trades have closed yet this week. '
                         'Realized win-rate and average R appear here once stops/targets fill.</p>')

    # ---- trades opened list ----
    if trades:
        rows = ""
        for t in trades:
            if t.get("event") == "open_option":
                what = f'{t["ticker"]} CALL ${t.get("strike")} ({t.get("dte")}d)'
                detail = f'max loss ${t.get("max_loss", 0):,.0f}'
            else:
                what = f'{t["ticker"]} x{t.get("qty")}'
                detail = f'risk ${t.get("dollar_risk", 0):,.0f}'
            when = str(t.get("timestamp", ""))[:10]
            rows += (f'<div style="padding:6px 0;border-bottom:1px solid #eef2f7">'
                     f'<b>{html.escape(what)}</b> '
                     f'<span style="color:{MUTED};font-size:12px">· {when} · '
                     f'conviction {t.get("conviction", 0):.0f} · {detail}</span></div>')
        trades_body = rows
    else:
        trades_body = '<p style="color:#64748b">No trades opened this week.</p>'

    # ---- positions ----
    if positions:
        prow = ""
        for p in ranked:
            roi = (p.get("unrealized_plpc") or 0) * 100
            pl = p.get("unrealized_pl") or 0
            c = POS if pl >= 0 else NEG
            prow += (f'<tr><td style="font-weight:600">{p["symbol"]}</td>'
                     f'<td style="color:{c}">{_signed(pl, money=True)}</td>'
                     f'<td style="color:{c}">{_signed(roi, pct=True)}</td></tr>')
        pos_body = ('<table style="width:100%;border-collapse:collapse;font-size:13px">'
                    '<thead><tr style="text-align:left;color:#64748b;font-size:11px">'
                    '<th style="padding:6px 8px">Symbol</th><th>Unrealized P&L</th><th>ROI</th>'
                    f'</tr></thead><tbody>{prow}</tbody></table>')
    else:
        pos_body = '<p style="color:#64748b">No open positions.</p>'

    beat = ("" if spy_pct is None else
            (" — beating the S&P" if wk_pct > spy_pct else " — trailing the S&P"))
    doc = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Weekly Summary {today.isoformat()}</title></head>
<body style="margin:0;background:{BG};font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;color:{INK}">
<div style="max-width:820px;margin:0 auto;padding:24px 18px">
  <div style="background:linear-gradient(135deg,#0f172a,#1e3a8a);border-radius:16px;padding:22px 24px;color:#fff;margin-bottom:18px">
    <div style="font-size:20px;font-weight:700">📊 Weekly Performance — week ending {today.strftime('%b %d, %Y')}</div>
    <div style="margin-top:10px;font-size:15px;opacity:.95">The account is
      {('up' if wk_pl>=0 else 'down')} {_signed(wk_pl, money=True)} ({_signed(wk_pct, pct=True)}) this week{beat}.
      {len(trades)} new trade(s) opened.</div>
  </div>
  <div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:18px">{cards}</div>
  {_section("Equity this week", svg_equity_curve(eq))}
  {_section("Realized results this week", realized_body)}
  {_section("Trades opened this week", trades_body)}
  {_section("Open positions", pos_body)}
  <div style="color:{MUTED};font-size:11px;text-align:center;padding:8px 16px 24px">
    Paper-trading performance, for research. Realized win-rate and average R will be
    added as exit-tracking matures. Not investment advice.</div>
</div></body></html>"""

    path = REPORTS_DIR / f"{today.isoformat()}_weekly.html"
    path.write_text(doc)

    best = ranked[0] if ranked else None
    worst = ranked[-1] if ranked else None
    sms = (f"📊 Weekly Summary — {today.strftime('%b %d')}\n"
           f"Equity: {_money(acct.equity)}\n"
           f"This week: {_signed(wk_pl, money=True)} ({_signed(wk_pct, pct=True)})"
           + (f" · S&P {_signed(spy_pct, pct=True)}" if spy_pct is not None else "") + "\n"
           f"Trades opened: {len(trades)} ({n_eq} stock, {n_opt} options)\n"
           f"Open: {len(positions)} ({hit:.0f}% green)")
    if closes:
        sms += (f"\nClosed: {len(closes)} · {win_rate:.0f}% win · "
                f"avg {avg_r:+.2f}R · realized {_signed(realized, money=True)}")
    if best and worst and best is not worst:
        sms += (f"\nBest {best['symbol']} {_signed((best.get('unrealized_plpc') or 0)*100, pct=True)}"
                f" · Worst {worst['symbol']} {_signed((worst.get('unrealized_plpc') or 0)*100, pct=True)}")
    sms += "\n\nFull summary saved on your Mac."

    meta = {"sms": sms, "wk_pl": wk_pl, "wk_pct": wk_pct}
    return doc, path, meta
