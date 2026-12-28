#!/usr/bin/env python3
"""
The always-on agent pass — run frequently by the scheduler (e.g. every 15 min).

  - Market OPEN:   research the universe and place paper trades (if enabled).
  - Market CLOSED: research only (throttled ~hourly) and log emerging setups,
                   so the next open starts informed. No trades when closed.

Safe by design: trading still requires TRADING_ENABLED=true, respects all risk
limits, and the STOP_TRADING kill switch halts everything.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from daytrader.broker import Broker  # noqa: E402
from daytrader import agent  # noqa: E402
from daytrader.reconcile import reconcile_closed  # noqa: E402


def main() -> int:
    broker = Broker()

    # First, record any positions that have closed since last cycle (realized P&L).
    try:
        closed = reconcile_closed(broker)
        for c in closed:
            print(f"CLOSED {c['ticker']} {c['kind']}: "
                  f"P&L ${c['realized_pl']} (R {c['R']}, {'WIN' if c['win'] else 'loss'})")
    except Exception as e:
        print(f"[reconcile] skipped: {e}")

    # Drop a fresh live snapshot to the shared folder (every cycle, even off-hours).
    agent.write_status(broker)

    try:
        session = broker.session()        # 'regular' | 'pre' | 'after' | 'closed'
    except Exception:
        session = "closed"
    open_now = session == "regular"
    extended = session in ("pre", "after")

    # When the market is open, first manage option exits (take-profit / stop) so
    # winners are harvested and capital recycles before we look for new trades.
    if open_now:
        try:
            from daytrader.options import manage_option_exits
            for ex in manage_option_exits(broker):
                print(f"OPTION EXIT {ex['option_symbol']} ({ex['reason']}, "
                      f"{ex['plpc']:+.0f}%)")
        except Exception as e:
            print(f"[option-exits] skipped: {e}")
        # Software-managed stops/targets for fractional equity positions.
        try:
            from daytrader.levels import manage_equity_exits
            for ex in manage_equity_exits(broker):
                print(f"EQUITY EXIT {ex['ticker']} ({ex['reason']} @ ${ex['price']})")
        except Exception as e:
            print(f"[equity-exits] skipped: {e}")

    # Research runs continuously, 24/7. When fully closed it's throttled lightly
    # (~15 min); during regular/extended sessions it runs every cycle.
    if session == "closed" and not agent.research_due(15):
        print("Market closed and researched recently — skipping this cycle.")
        return 0

    broker, ideas = agent.scan(broker=broker)
    stamp = {"regular": "OPEN", "pre": "PRE-MKT", "after": "AFTER-HRS"}.get(session, "CLOSED")
    print(f"[{stamp}] {len(ideas)} idea(s) after research.")

    if extended:
        # Pre/after-market: great-play STOCK entries only, limit + slippage-capped.
        ext = agent.execute_extended(broker, ideas, session)
        if ext is None:
            print("[extended] off or no great-play opportunity.")
        else:
            print(f"Extended-hours: {len(ext.placed)} placed, {len(ext.skipped)} skipped")
            for p in ext.placed:
                print(f"  PLACED {p['ticker']} x{p['qty']:g} @ limit ${p['limit']} "
                      f"({session}, no stop until open)")
        # Also keep the watch list fresh during extended hours.
        agent.log_watch(ideas)
        agent.mark_research()
        return 0

    if open_now:
        # Normal trading happens on a ~15-min cadence. Between those sweeps, the
        # 5-min heartbeat still fires the OPPORTUNITY BYPASS: any idea clearing the
        # great-play bar (edge >= bypass_edge) is traded immediately instead of
        # waiting for the next sweep.
        full_due = agent.trade_pass_due(15)
        if full_due:
            eq, opt = agent.execute(broker, ideas)
            agent.mark_trade_pass()
            print("[full sweep]")
        else:
            eq, opt = agent.execute(broker, ideas, only_exceptional=True)
            placed_n = len(eq.placed) + (len(opt.placed) if opt else 0)
            print(f"[bypass scan] {placed_n} great-play(s) acted on between sweeps.")
        print(f"Equities: {eq.summary()}")
        for p in eq.placed:
            print(f"  PLACED {p['ticker']} x{p['qty']:g} (risk ${p['dollar_risk']})")
        if opt:
            print(f"Options: {opt.summary()}")
            for p in opt.placed:
                print(f"  PLACED {p['ticker']} {p['option_symbol']} x{p['contracts']:g} "
                      f"(max loss ${p['max_loss']})")
    else:
        # Market closed: research and log emerging setups (incl. any great plays),
        # so the moment the market opens the next sweep can act on them. Equities
        # and options cannot be ordered outside market hours by exchange rule.
        agent.log_watch(ideas)
        agent.mark_research()
        great = [i for i in ideas if (getattr(i, "edge", 0.0) or 0.0) >= 112.0]
        extra = f" ({len(great)} great-play(s) queued for the open)" if great else ""
        print(f"Logged {len(ideas)} emerging setup(s) to watch list (market closed).{extra}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
