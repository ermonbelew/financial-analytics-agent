#!/usr/bin/env python3
"""
One-time portfolio reset — sell ALL current holdings so the agent can redeploy
under the percentage-gains mandate (2026-07-07).

What it does, in order:
  1. Shows every open position and asks you to type SELL ALL to confirm
     (run with --yes to skip the prompt).
  2. Cancels ALL open orders first (bracket stops hold shares hostage;
     they must go before the shares can be sold).
  3. Market-sells every position, logs each sale to logs/trades.jsonl with
     the mandate-reset reason, and clears the software stop levels.

After it runs, the next 15-minute sweep sees a full cash balance and zero
positions, and buys the top-ranked ideas under the new scoring.

Notes:
  - Selling shares held from a PREVIOUS day is NOT a day trade, so this
    does not touch the PDT budget.
  - If the market is closed, the sells queue as DAY orders for the next
    regular open.
  - LIVE accounts still require ALLOW_LIVE_ORDERS=true in .env (same guard
    as the agent). This script never bypasses it.

Usage:
    python scripts/liquidate.py          # interactive confirm
    python scripts/liquidate.py --yes    # no prompt (for your own scripting)
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from daytrader.broker import Broker            # noqa: E402
from daytrader.levels import clear_level       # noqa: E402
from daytrader.tradelog import log_trade       # noqa: E402


def main() -> int:
    assume_yes = "--yes" in sys.argv

    broker = Broker()
    acct = broker.get_account()
    positions = broker.get_positions()
    open_orders = broker.get_orders(status="open")

    print(f"Account mode: {broker.settings.mode} | equity ${acct.equity:,.2f} "
          f"| cash ${acct.cash:,.2f}")
    if not positions:
        print("No open positions — nothing to liquidate.")
        # Still clear any stray open orders so cash isn't reserved.
        if open_orders:
            print(f"Cancelling {len(open_orders)} stray open order(s)...")
            broker.cancel_all_orders()
        return 0

    print(f"\n{len(positions)} position(s) to sell:")
    for p in positions:
        print(f"  {p['symbol']:<8} qty {p['qty']:<10} "
              f"value ${p.get('market_value') or 0:,.2f}  "
              f"P/L ${p.get('unrealized_pl') or 0:+,.2f} "
              f"({(p.get('unrealized_plpc') or 0) * 100:+.1f}%)")
    if open_orders:
        print(f"\n{len(open_orders)} open order(s) will be cancelled first.")

    if not assume_yes:
        answer = input('\nType "SELL ALL" to confirm liquidation: ').strip()
        if answer != "SELL ALL":
            print("Aborted — nothing sold.")
            return 1

    # 1) Cancel open orders (bracket stops reserve the shares).
    if open_orders:
        broker.cancel_all_orders()
        print(f"Cancelled {len(open_orders)} open order(s).")

    # 2) Sell everything.
    sold, failed = 0, 0
    for p in positions:
        sym, qty = p["symbol"], abs(p["qty"])
        try:
            order = broker.place_market_order(sym, qty, side="sell")
        except Exception as e:
            failed += 1
            print(f"  FAILED  {sym}: {e}")
            log_trade({"event": "liquidate_error", "ticker": sym, "error": str(e)})
            continue
        sold += 1
        try:
            clear_level(sym)
        except Exception:
            pass
        log_trade({
            "event": "liquidate", "ticker": sym, "qty": qty,
            "unrealized_pl": round(p.get("unrealized_pl") or 0, 2),
            "reason": ("Mandate reset (2026-07-07): full liquidation to redeploy "
                       "into higher-volatility % -gains basket. User-initiated."),
            "order_id": order.get("id"),
        })
        print(f"  SOLD    {sym} x{qty}")

    print(f"\nDone: {sold} sold, {failed} failed.")
    print("Next 15-min sweep will redeploy cash under the new strategy.")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
