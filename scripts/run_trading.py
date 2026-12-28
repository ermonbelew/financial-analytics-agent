#!/usr/bin/env python3
"""
Manual research-and-trade pass (PAPER) — for testing on demand.

Prints the ideas the agent would act on, then executes them through the same
risk-gated path the scheduled agent uses. Trading still requires
TRADING_ENABLED=true (otherwise it's a DRY RUN that places nothing).

    python scripts/run_trading.py            # watchlist only
    python scripts/run_trading.py --full     # also scan the S&P 500
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from daytrader import agent  # noqa: E402


def main() -> int:
    full = "--full" in sys.argv
    from daytrader.config import load_settings
    mode = load_settings().mode  # PAPER or LIVE — reflects actual account
    print(f"Research-and-trade pass ({mode})\n")
    if mode == "LIVE":
        print("*** LIVE ACCOUNT — orders here use REAL money. ***\n")

    broker, ideas = agent.scan(full=full)
    if not ideas:
        print("No ideas cleared conviction/reward after research.")
        return 0

    print(f"Top ideas ({len(ideas)}):")
    for i in ideas:
        print(f"  {i.ticker}: entry ${i.entry} | stop ${i.stop} | target ${i.target} "
              f"| R:R {i.reward_risk:.1f} | conviction {i.conviction:.0f}")
        print(f"      thesis: {'; '.join(i.thesis)}")

    eq, opt = agent.execute(broker, ideas)
    print(f"\nEquities: {eq.summary()}")
    for p in eq.placed:
        print(f"  PLACED {p['ticker']} x{p['qty']:g} @ ~${p['entry']} "
              f"(risk ${p['dollar_risk']}, stop ${p['stop']}, target ${p['target']})")
    for s in eq.skipped:
        print(f"  skipped {s['ticker']}: {s['reason']}")
    if opt:
        print(f"\nOptions: {opt.summary()}")
        for p in opt.placed:
            print(f"  PLACED {p['ticker']} {p['option_symbol']} x{p['contracts']:g} "
                  f"(max loss ${p['max_loss']}, premium ${p['premium']})")
        for s in opt.skipped:
            print(f"  skipped {s['ticker']}: {s['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
