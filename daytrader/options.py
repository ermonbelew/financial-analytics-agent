"""
Options module — defined-risk long calls on high-conviction bullish names.

Why long calls: the maximum loss is the premium paid (known up front), which fits
the "aggressive but the downside is capped" mandate. No naked/short options.

Selection logic for a bullish idea:
  - pick the expiration closest to a target days-to-expiry (default ~35 DTE)
  - within that expiration, pick the strike nearest at-the-money
  - price it at the ask; size it via the RiskManager's options premium cap

Sizing and the master trading switch still run through RiskManager, so options
can never exceed the per-trade premium cap or trade while disabled.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

import os

from .broker import Broker
from .risk import RiskManager
from .tradelog import log_trade
from .config import _load_dotenv


@dataclass
class OptionPick:
    option_symbol: str
    underlying: str
    expiration: str
    strike: float
    option_type: str
    premium: float            # per-share ask (cost per contract = premium * 100)
    dte: int

    @property
    def cost_per_contract(self) -> float:
        return self.premium * 100.0


def _dte(expiration) -> int:
    d = expiration.date() if hasattr(expiration, "date") else expiration
    if isinstance(d, str):
        d = dt.date.fromisoformat(d)
    return (d - dt.date.today()).days


def select_long_call(broker: Broker, underlying: str, underlying_price: float,
                     target_dte: int = 35) -> OptionPick | None:
    """Choose an ~ATM call near the target expiration. None if unavailable."""
    try:
        contracts = broker.get_option_contracts(
            underlying, dte_min=max(7, target_dte - 15),
            dte_max=target_dte + 20, option_type="call")
    except Exception:
        return None
    if not contracts:
        return None

    # 1. expiration closest to target DTE
    exps = {str(c.expiration_date) for c in contracts}
    best_exp = min(exps, key=lambda e: abs(_dte(e) - target_dte))
    same_exp = [c for c in contracts if str(c.expiration_date) == best_exp]

    # 2. strike nearest at-the-money
    def strike(c) -> float:
        try:
            return float(c.strike_price)
        except (TypeError, ValueError):
            return 0.0

    pick = min(same_exp, key=lambda c: abs(strike(c) - underlying_price))

    # 3. price it
    quote = broker.get_option_quote(pick.symbol)
    ask = quote.get("ask", 0.0)
    if ask <= 0:
        return None

    return OptionPick(
        option_symbol=pick.symbol, underlying=underlying, expiration=best_exp,
        strike=strike(pick), option_type="call", premium=ask, dte=_dte(best_exp),
    )


def _is_option_symbol(sym: str) -> bool:
    """OCC option symbols contain digits (e.g. TSM260724C00430000); equities don't."""
    return any(ch.isdigit() for ch in (sym or ""))


def manage_option_exits(broker: Broker | None = None) -> list[dict]:
    """
    Close long option positions that have hit a take-profit or stop level.
    This is what makes options recycle capital instead of riding to expiration.

    Thresholds (env-tunable, on the option's own P&L):
        OPTION_TAKE_PROFIT_PCT  default 60   (sell to lock in a +60% gain)
        OPTION_STOP_PCT         default 50   (sell to cut a -50% loss)

    Selling to reduce risk is always allowed (even if new entries are disabled),
    but the STOP_TRADING kill switch still halts everything via the order guard.
    """
    _load_dotenv()
    broker = broker or Broker()
    tp = float(os.environ.get("OPTION_TAKE_PROFIT_PCT", "60")) / 100.0
    sl = float(os.environ.get("OPTION_STOP_PCT", "50")) / 100.0

    closed: list[dict] = []
    try:
        positions = broker.get_positions()
    except Exception:
        return closed

    for p in positions:
        sym = p["symbol"]
        if not _is_option_symbol(sym):
            continue  # equities manage themselves via bracket orders
        plpc = p.get("unrealized_plpc") or 0.0
        if plpc >= tp or plpc <= -abs(sl):
            reason = "take_profit" if plpc >= tp else "stop"
            try:
                broker.place_option_order(sym, abs(p["qty"]), side="sell")
                rec = {"event": "option_exit", "option_symbol": sym,
                       "plpc": round(plpc * 100, 1), "reason": reason}
                log_trade(rec)
                closed.append(rec)
            except Exception as e:
                log_trade({"event": "option_exit_error", "option_symbol": sym, "error": str(e)})
    return closed


@dataclass
class OptionResult:
    placed: list[dict] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)

    def summary(self) -> str:
        return f"{len(self.placed)} option trades placed, {len(self.skipped)} skipped"


class OptionsExecutor:
    """Places defined-risk long-call paper trades for given (idea, pick) pairs."""

    def __init__(self, broker: Broker | None = None, risk: RiskManager | None = None):
        self.broker = broker or Broker()
        self.risk = risk or RiskManager()

    def run(self, picks: list[tuple]) -> OptionResult:
        """
        picks: list of (idea, OptionPick) tuples. `idea` carries conviction/thesis.
        """
        res = OptionResult()
        acct = self.broker.get_account()
        halted, why = self.risk.trading_halted(acct, acct.day_pl_pct)
        if halted:
            for idea, _ in picks:
                res.skipped.append({"ticker": idea.ticker, "reason": why})
            return res

        open_count = len(self.broker.get_positions())
        # Track cash as we place orders so the account spreads across names instead
        # of trying to allocate the full budget to each (which would error out).
        remaining_cash = getattr(acct, "cash", None)
        for idea, pick in picks:
            if pick is None:
                res.skipped.append({"ticker": idea.ticker, "reason": "no option found"})
                continue
            decision = self.risk.size_options_trade(
                equity=acct.equity, contract_price=pick.premium, open_positions=open_count,
                conviction=getattr(idea, "conviction", 0.0),
                edge=getattr(idea, "edge", None), dte=getattr(pick, "dte", None),
                cash=remaining_cash)
            if not decision.approved:
                res.skipped.append({"ticker": idea.ticker, "reason": decision.reason})
                log_trade({"event": "skip_option", "ticker": idea.ticker,
                           "reason": decision.reason})
                continue
            try:
                order = self.broker.place_option_order(pick.option_symbol, decision.qty, "buy")
            except Exception as e:
                res.skipped.append({"ticker": idea.ticker, "reason": f"order error: {e}"})
                log_trade({"event": "error_option", "ticker": idea.ticker, "error": str(e)})
                continue
            open_count += 1
            if remaining_cash is not None:
                remaining_cash = max(0.0, remaining_cash - decision.notional)
            rec = {
                "event": "open_option", "ticker": idea.ticker,
                "option_symbol": pick.option_symbol, "type": "call",
                "strike": pick.strike, "expiration": pick.expiration, "dte": pick.dte,
                "contracts": decision.qty, "premium": pick.premium,
                "max_loss": round(decision.dollar_risk, 2),
                "conviction": idea.conviction, "thesis": idea.thesis,
                "order_id": order.get("id"),
            }
            res.placed.append(rec)
            log_trade(rec)
        return res
