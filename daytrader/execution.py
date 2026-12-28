"""
Execution engine — turns approved trade ideas into (paper) orders.

Flow for each idea:
  1. Global halt checks (trading enabled? kill switch? daily loss limit?)
  2. Risk sizing (RiskManager decides qty or rejects)
  3. Place a bracket order (entry + take-profit + stop-loss) via Alpaca
  4. Log the action with its full thesis

Defaults to PAPER through the Broker. Nothing here can exceed the risk limits.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from .broker import Broker
from .risk import RiskManager, RiskConfig
from .strategy import TradeIdea, chase_guard
from .tradelog import log_trade
from .config import _load_dotenv
from .levels import set_level
from .journal import size_multiplier


def _flag(name: str, default: str = "false") -> bool:
    _load_dotenv()
    return os.environ.get(name, default).strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class ExecutionResult:
    placed: list[dict]
    skipped: list[dict]

    def summary(self) -> str:
        return f"{len(self.placed)} placed, {len(self.skipped)} skipped"


class Executor:
    def __init__(self, broker: Broker | None = None,
                 risk: RiskManager | None = None):
        self.broker = broker or Broker()
        self.risk = risk or RiskManager()

    def run(self, ideas: list[TradeIdea]) -> ExecutionResult:
        placed: list[dict] = []
        skipped: list[dict] = []

        acct = self.broker.get_account()
        halted, why = self.risk.trading_halted(acct, acct.day_pl_pct)
        if halted:
            for idea in ideas:
                skipped.append({"ticker": idea.ticker, "reason": why})
            log_trade({"event": "halt", "reason": why, "n_ideas": len(ideas)})
            return ExecutionResult(placed, skipped)

        positions = self.broker.get_positions()
        held = {p["symbol"] for p in positions}
        open_count = len(positions)
        gross = sum((p.get("market_value") or 0.0) for p in positions)
        cash = getattr(acct, "cash", None)

        # Small accounts use FRACTIONAL shares (dollar notional) so any-priced stock
        # is tradeable. Fractional orders can't be bracketed, so the stop/target are
        # recorded to levels.py and enforced by manage_equity_exits each cycle.
        use_fractional = (_flag("FRACTIONAL_ENABLED", "true")
                          and self.risk.cfg.is_small_account(acct.equity))

        for idea in ideas:
            if idea.ticker in held:
                skipped.append({"ticker": idea.ticker, "reason": "already held"})
                continue

            # --- Journal feedback: setups that demonstrably lose get cut ----
            mult = size_multiplier(getattr(idea, "setup", None))
            if mult <= 0.0:
                reason = (f"setup '{idea.setup}' disabled by journal "
                          f"(proven negative expectancy)")
                skipped.append({"ticker": idea.ticker, "reason": reason})
                log_trade({"event": "skip", "ticker": idea.ticker, "reason": reason})
                continue

            # --- Entry-zone check at ORDER time (chase guard) ---------------
            # The idea was built from a scan minutes ago; verify the live price
            # is still inside the zone. Outside the zone = no trade, re-check
            # next cycle. Missing a move is acceptable; chasing it is not.
            live = None
            if getattr(idea, "entry_hi", 0.0):
                try:
                    q = self.broker.get_latest_quote(idea.ticker)
                    live = q.get("ask_price") or q.get("last_price")
                except Exception:
                    live = None
                ok, why = chase_guard(idea, live)
                if not ok:
                    skipped.append({"ticker": idea.ticker, "reason": why})
                    log_trade({"event": "skip", "ticker": idea.ticker,
                               "reason": why, "setup": getattr(idea, "setup", "")})
                    continue

            if use_fractional:
                decision = self.risk.size_equity_notional(
                    equity=acct.equity, entry=idea.entry, stop=idea.stop,
                    open_positions=open_count, gross_exposure=gross,
                    conviction=getattr(idea, "conviction", 0.0),
                    edge=getattr(idea, "edge", None), cash=cash,
                )
            else:
                decision = self.risk.size_equity_trade(
                    equity=acct.equity, entry=idea.entry, stop=idea.stop,
                    open_positions=open_count, gross_exposure=gross,
                    conviction=getattr(idea, "conviction", 0.0),
                    edge=getattr(idea, "edge", None), cash=cash,
                )
            if not decision.approved:
                skipped.append({"ticker": idea.ticker, "reason": decision.reason})
                log_trade({"event": "skip", "ticker": idea.ticker,
                           "reason": decision.reason, "thesis": idea.thesis})
                continue

            # Journal size multiplier (0.5 = probation, 1.25 = proven edge)
            if mult != 1.0:
                decision.notional = round(decision.notional * mult, 2)
                decision.qty = decision.qty * mult if use_fractional else float(int(decision.qty * mult))
                decision.dollar_risk = round(decision.dollar_risk * mult, 2)
                if decision.notional < 1.0 or decision.qty < (0.001 if use_fractional else 1):
                    skipped.append({"ticker": idea.ticker,
                                    "reason": f"size below minimum after journal multiplier x{mult}"})
                    continue

            # Anchor entry accounting at the live price when we have it (we
            # verified it's inside the zone), not the scan-time midpoint.
            entry_px = live if live else idea.entry
            atr_dollars = (getattr(idea, "atr_pct", 0.0) or 0.0) / 100.0 * entry_px

            try:
                if use_fractional:
                    order = self.broker.place_notional_order(
                        idea.ticker, decision.notional, side="buy")
                    # Record the full staged exit plan for the position manager.
                    set_level(idea.ticker, idea.stop, idea.target, entry_px,
                              t1=getattr(idea, "t1", None) or None,
                              t2=getattr(idea, "t2", None) or None,
                              runner=getattr(idea, "runner", None) or None,
                              atr=atr_dollars or None,
                              setup=getattr(idea, "setup", None),
                              max_hold_days=getattr(idea, "max_hold_days", None))
                else:
                    order = self.broker.place_bracket_order(
                        symbol=idea.ticker, qty=decision.qty,
                        take_profit=idea.target, stop_loss=idea.stop, side="buy",
                    )
            except Exception as e:
                skipped.append({"ticker": idea.ticker, "reason": f"order error: {e}"})
                log_trade({"event": "error", "ticker": idea.ticker, "error": str(e)})
                continue

            open_count += 1
            gross += decision.notional
            if cash is not None:
                cash = max(0.0, cash - decision.notional)
            rec = {
                "event": "open", "ticker": idea.ticker, "side": "long",
                "fractional": use_fractional,
                "setup": getattr(idea, "setup", ""),
                "entry_zone": [getattr(idea, "entry_lo", None),
                               getattr(idea, "entry_hi", None)],
                "qty": round(decision.qty, 4), "entry": round(entry_px, 4),
                "stop": idea.stop,
                "t1": getattr(idea, "t1", None), "t2": getattr(idea, "t2", None),
                "runner": getattr(idea, "runner", None),
                "target": idea.target, "conviction": idea.conviction,
                "expected_hold": getattr(idea, "expected_hold", ""),
                "size_mult": mult,
                "dollar_risk": round(decision.dollar_risk, 2),
                "notional": round(decision.notional, 2),
                "reward_risk": round(idea.reward_risk, 2),
                "thesis": idea.thesis, "order_id": order.get("id"),
            }
            placed.append(rec)
            log_trade(rec)

        return ExecutionResult(placed, skipped)
