#!/usr/bin/env python3
"""
READ-ONLY live account check. Places NO orders. Safe to run on a live account.

Confirms your live Alpaca keys work and the account is funded before the agent
starts trading real money.

    python scripts/verify_live.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from daytrader.config import load_settings  # noqa: E402
from daytrader.broker import Broker  # noqa: E402


def main() -> int:
    s = load_settings()
    print("\nDay Trade Agent — LIVE connection check (read-only)\n" + "=" * 55)
    print(f"Mode: {s.mode}")
    if s.paper:
        print("[i] ALPACA_PAPER is true — this is the PAPER account, not live.")
    try:
        b = Broker(s)
        a = b.get_account()
    except Exception as e:
        print(f"[FAIL] Could not reach account. Check keys / funding.\n{e}")
        return 1
    print("[OK] Account reached.\n")
    print(a.pretty())
    print()
    print(f"Live orders armed (ALLOW_LIVE_ORDERS): {b.allow_live_orders}")
    if not s.paper and not b.allow_live_orders:
        print("[i] Live mode but orders NOT armed — bot will refuse to place trades.")
    if not s.paper and b.allow_live_orders:
        print("[!] LIVE + ARMED: the scheduled agent WILL place real-money orders.")
    try:
        c = b.market_clock()
        print(f"\nMarket open: {c['is_open']} (next close {c['next_close']})")
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
