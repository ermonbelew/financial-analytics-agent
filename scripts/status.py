#!/usr/bin/env python3
"""
Live account status — the authoritative, up-to-the-second read.

Pulls your CURRENT equity, day P&L, cash, and every open position with its live
unrealized P&L straight from Alpaca. Run any time you want the real number:

    python scripts/status.py
"""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from daytrader.broker import Broker  # noqa: E402


def main() -> int:
    broker = Broker()
    acct = broker.get_account()
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    print(f"\nDay Trade Agent — live status @ {now}")
    print("=" * 56)
    sign = "+" if acct.day_pl >= 0 else "-"
    print(f"Equity:        ${acct.equity:,.2f}")
    print(f"Today's P&L:   {sign}${abs(acct.day_pl):,.2f} ({acct.day_pl_pct:+.2f}%)")
    print(f"Cash:          ${acct.cash:,.2f}   Buying power: ${acct.buying_power:,.2f}")
    try:
        print(f"Market open:   {broker.is_market_open()}")
    except Exception:
        pass
    print("-" * 56)

    positions = broker.get_positions()
    if not positions:
        print("No open positions.")
        return 0

    positions.sort(key=lambda p: (p.get("unrealized_pl") or 0), reverse=True)
    total = 0.0
    print(f"{'Symbol':<22}{'Mkt Value':>12}{'Unreal P&L':>14}{'ROI':>9}")
    for p in positions:
        pl = p.get("unrealized_pl") or 0.0
        roi = (p.get("unrealized_plpc") or 0.0) * 100
        total += pl
        mv = p.get("market_value") or 0.0
        print(f"{p['symbol']:<22}{mv:>12,.2f}{pl:>+14,.2f}{roi:>+8.1f}%")
    print("-" * 56)
    print(f"{'Total unrealized P&L':<22}{'':>12}{total:>+14,.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
