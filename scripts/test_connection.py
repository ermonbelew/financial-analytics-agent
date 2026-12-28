#!/usr/bin/env python3
"""
Connection test for the Day Trade Agent.

Verifies end-to-end that the agent can talk to your Alpaca PAPER account:
  1. Credentials load and validate
  2. Account is reachable (shows equity, cash, buying power)
  3. Market data works (live quote + recent bars)
  4. Order pipeline works (places a tiny paper order, then cancels it)

Run from the project root:
    python scripts/test_connection.py

Nothing here risks real money as long as ALPACA_PAPER=true in your .env.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

# Allow running directly without installing the package
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from daytrader.broker import Broker  # noqa: E402
from daytrader.config import load_settings  # noqa: E402

TEST_SYMBOL = "AAPL"


def line(char: str = "-", n: int = 60) -> None:
    print(char * n)


def main() -> int:
    print("\nDay Trade Agent — connection test")
    line("=")

    # 1. Settings -----------------------------------------------------------
    settings = load_settings()
    print(f"Mode: {settings.mode}")
    if not settings.paper:
        print("\n[!] WARNING: ALPACA_PAPER is not true. This test only runs on paper.")
        print("    Set ALPACA_PAPER=true in your .env and re-run.")
        return 1

    try:
        broker = Broker(settings)
    except Exception as e:
        print(f"\n[FAIL] Could not initialise broker:\n{e}")
        return 1
    print("[OK] Credentials loaded and broker initialised.")
    line()

    # 2. Account ------------------------------------------------------------
    try:
        acct = broker.get_account()
    except Exception as e:
        print(f"[FAIL] Could not reach account. Check your API keys.\n{e}")
        return 1
    print("[OK] Connected to Alpaca paper account:\n")
    print(acct.pretty())
    if acct.trading_blocked:
        print("\n[!] Trading is currently blocked on this account.")
    line()

    # 3. Market data --------------------------------------------------------
    try:
        clock = broker.market_clock()
        print(f"Market open right now: {clock['is_open']}  "
              f"(next open {clock['next_open']}, next close {clock['next_close']})")
        quote = broker.get_latest_quote(TEST_SYMBOL)
        print(f"[OK] Live quote {TEST_SYMBOL}: "
              f"bid ${quote['bid_price']:.2f} / ask ${quote['ask_price']:.2f}")
        bars = broker.get_recent_bars(TEST_SYMBOL, days=10)
        if bars:
            last = bars[-1]
            print(f"[OK] Recent bars: {len(bars)} days, "
                  f"last close ${last['close']:.2f} on {last['timestamp'][:10]}")
    except Exception as e:
        print(f"[WARN] Market data call failed (data subscription or hours?):\n{e}")
    line()

    # 4. Order pipeline -----------------------------------------------------
    print("Testing order pipeline with a tiny, far-from-market limit order...")
    try:
        quote = broker.get_latest_quote(TEST_SYMBOL)
        # Bid far below market so it will NOT fill; we cancel it immediately.
        safe_limit = round(quote["bid_price"] * 0.5, 2)
        order = broker.place_limit_order(TEST_SYMBOL, qty=1, limit_price=safe_limit, side="buy")
        print(f"[OK] Placed test order {order['id'][:8]}... "
              f"({order['symbol']} x1 @ ${safe_limit}, status {order['status']})")
        time.sleep(1.5)
        broker.cancel_order(order["id"])
        print("[OK] Cancelled test order. Order pipeline works.")
    except Exception as e:
        print(f"[FAIL] Order pipeline error:\n{e}")
        return 1
    line("=")

    print("\nAll systems go. The agent is connected to your Alpaca paper account.")
    print("Next step: build the daily research engine.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
