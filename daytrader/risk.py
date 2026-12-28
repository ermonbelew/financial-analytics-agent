"""
Risk manager — the safety core.

Every proposed trade must pass through here before it can execute. These are
HARD limits enforced in code: the strategy cannot override them. The goal is
simple — no single trade, and no single bad day, can blow up the account.

Defaults are conservative and tunable in one place (RiskConfig). All percentages
are of current account equity unless noted.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
KILL_SWITCH = PROJECT_ROOT / "STOP_TRADING"   # create this file to halt all trading


@dataclass
class RiskConfig:
    # Per-trade base sizes (low/normal conviction)
    equity_risk_base_pct: float = 1.5        # % of equity at risk if stop hit
    options_premium_base_pct: float = 2.0    # % of equity premium on an options trade

    # Conviction scaling (Aggressive tier) — top-conviction ideas size up toward
    # these maxima. Interpolated linearly between scale_start and scale_full.
    equity_risk_max_pct: float = 2.5
    options_premium_max_pct: float = 4.0
    conviction_scale_start: float = 85.0
    conviction_scale_full: float = 92.0

    # Concentration / portfolio — target basket: 5-10 positions at 8-20% each
    # (Ermon 2026-07-07, percentage-gains mandate).
    max_position_pct: float = 20.0           # max % of equity in one name
    min_position_pct: float = 8.0            # floor: token positions can't move the needle
    max_open_positions: int = 10
    max_gross_exposure_pct: float = 100.0    # total invested vs equity (no leverage)

    # "Great play" override — only an idea whose combined evidence OVERFLOWS the
    # 0-100 scale (edge >= bypass_edge, i.e. strong technicals AND strong news AND
    # analysts AND social all at once) may exceed the position/exposure caps, up
    # to these hard ceilings. The daily/weekly loss halts still ALWAYS apply.
    bypass_edge: float = 112.0
    max_positions_hard: int = 13             # absolute ceiling even for great plays
    bypass_gross_exposure_pct: float = 120.0 # small margin allowance for great plays

    # Circuit breakers (these always hold, regardless of conviction)
    # Widened per Ermon (2026-06-18) to give the bot leeway to ride volatility on
    # real opportunities. These are aggressive: a 40% weekly halt lets the account
    # fall ~40% in a week before pausing. Tighten back toward 5%/10% to de-risk.
    daily_loss_halt_pct: float = 20.0        # stop new trades after this daily drawdown
    weekly_loss_halt_pct: float = 40.0       # pause for review after this weekly drawdown

    # --- Small-account mode (auto-applies while equity < small_account_equity) ---
    # When the account is small, the diversified, low-%-per-trade rules above don't
    # work (a 2% option budget on $1k = $20, can't buy a single contract). Below the
    # threshold we switch to a concentrated, conviction-gated playbook and respect
    # the FINRA Pattern-Day-Trader limit. These rules turn OFF automatically once the
    # account grows past small_account_equity, reverting to the diversified caps.
    small_account_equity: float = 25000.0    # PDT floor; below this, small-acct rules apply
    small_acct_max_positions: int = 6        # 2026-08 overhaul: focus. $1k across 10 names
                                             # was churn with no position mattering; 6 max,
                                             # and fewer is fine when setups are scarce.
    pdt_day_trade_limit: int = 3             # max day trades per rolling 5 business days

    # --- Rotation (Ermon, 2026-06-24) ---------------------------------------
    # When the account is full (at max positions) and a clearly stronger idea is
    # waiting, the agent may sell ONE current holding to free a slot+cash for it,
    # instead of skipping every new idea forever. The decision is PROJECTION vs
    # PROJECTION, not red vs green: each holding is re-scored on its forward
    # outlook with the same research pipeline used for new ideas. A losing
    # position the research still likes is KEPT; a position is only cut when an
    # incoming idea's forward conviction beats the weakest holding's by a clear
    # margin. Never rotates when the PDT day-trade budget is spent. The freed
    # slot is filled by the normal buy flow on a following pass (so we never buy
    # on unsettled sale proceeds).
    rotation_enabled: bool = True
    rotate_min_conviction: float = 80.0      # incoming idea must be at least this strong
    rotate_conviction_margin: float = 15.0   # and must beat the weakest holding by this much
                                             # (2026-08: widened from 10 — rotation churn fix)
    rotate_min_hold_days: int = 2            # a position gets time to develop before rotation
    max_rotations_per_day: int = 1           # rotation is a scalpel, not a conveyor belt
    reentry_cooldown_days: int = 3           # after any exit, the name must set up fresh
    # Small-account options policy (Ermon, 2026-06-18): SPREAD across the top few
    # high-conviction names rather than going all-in on one. Each option is capped
    # at small_acct_option_spread_pct of equity, and sizing is cash-aware, so ~$1k
    # naturally backs ~3 names. The aggressive 90% all-in is RESERVED for a rare,
    # near-dated, exceptional idea (edge overflow AND near-dated) — it does not
    # trigger on ordinary high conviction.
    small_acct_option_spread_pct: float = 30.0   # normal per-option cap (% of equity)
    small_acct_option_max_pct: float = 90.0      # reserved ceiling for near-dated exceptional
    small_acct_option_min_conviction: float = 85.0
    small_acct_option_neardate_dte: int = 14     # at/under this DTE counts as "near-dated"
    # Idle-cash deployment: if a full risk-based size won't fit but there's at least
    # this much cash, buy whole affordable shares instead of skipping the idea.
    small_acct_min_cash_deploy: float = 50.0

    # Master switch — trading is OFF unless explicitly enabled.
    trading_enabled: bool = False

    def is_small_account(self, equity: float) -> bool:
        return equity < self.small_account_equity

    def scaled_pct(self, base: float, mx: float, conviction: float) -> float:
        """Interpolate a per-trade % between base and max by conviction."""
        if conviction <= self.conviction_scale_start:
            return base
        if conviction >= self.conviction_scale_full:
            return mx
        frac = ((conviction - self.conviction_scale_start) /
                (self.conviction_scale_full - self.conviction_scale_start))
        return base + frac * (mx - base)


@dataclass
class RiskDecision:
    approved: bool
    reason: str
    qty: float = 0.0                         # sized quantity (shares or contracts)
    dollar_risk: float = 0.0                 # $ at risk if stop hit
    notional: float = 0.0                    # $ committed


class RiskManager:
    def __init__(self, config: RiskConfig | None = None):
        self.cfg = config or RiskConfig()

    # ------------------------------------------------------------- gating
    def trading_halted(self, account, day_pl_pct: float) -> tuple[bool, str]:
        """Global checks that block ALL new trades. Returns (halted, reason)."""
        if not self.cfg.trading_enabled:
            return True, "Trading is disabled (trading_enabled=False)."
        if KILL_SWITCH.exists():
            return True, f"Kill switch active (delete {KILL_SWITCH.name} to resume)."
        if getattr(account, "trading_blocked", False):
            return True, "Broker reports trading_blocked on the account."
        if day_pl_pct <= -abs(self.cfg.daily_loss_halt_pct):
            return True, (f"Daily loss halt: down {day_pl_pct:.1f}% "
                          f"(limit {self.cfg.daily_loss_halt_pct:.1f}%). No new trades today.")
        return False, "OK"

    # --------------------------------------------------------- sizing
    def size_equity_trade(self, *, equity: float, entry: float, stop: float,
                          open_positions: int, gross_exposure: float,
                          conviction: float = 0.0, edge: float | None = None,
                          cash: float | None = None) -> RiskDecision:
        """
        Size a long equity trade so the loss at the stop = a conviction-scaled %
        of equity, then clamp by concentration / exposure / position-count limits.
        A "great play" (edge >= bypass_edge) may exceed the normal position and
        exposure caps, up to the hard ceilings.

        Small-account idle-cash fallback: if the normal risk-based size rounds to
        zero (common on a small account holding expensive stocks) but there's at
        least small_acct_min_cash_deploy in cash, buy whole affordable shares with
        the cash on hand instead of skipping the idea — capped by the concentration
        and exposure limits so it still can't over-commit.
        """
        if entry <= 0 or stop <= 0:
            return RiskDecision(False, "Invalid entry/stop price.")
        if stop >= entry:
            return RiskDecision(False, "Stop must be below entry for a long.")

        exceptional = edge is not None and edge >= self.cfg.bypass_edge
        max_pos = self.cfg.max_positions_hard if exceptional else self.cfg.max_open_positions
        gross_cap_pct = (self.cfg.bypass_gross_exposure_pct if exceptional
                         else self.cfg.max_gross_exposure_pct)
        if open_positions >= max_pos:
            return RiskDecision(False, f"At max open positions ({max_pos}).")

        risk_pct = self.cfg.scaled_pct(
            self.cfg.equity_risk_base_pct, self.cfg.equity_risk_max_pct, conviction)
        risk_per_share = entry - stop
        dollar_risk_budget = equity * (risk_pct / 100.0)
        qty = dollar_risk_budget / risk_per_share

        # Concentration clamp
        max_notional = equity * (self.cfg.max_position_pct / 100.0)
        if qty * entry > max_notional:
            qty = max_notional / entry

        # Gross-exposure clamp (great plays get a small margin allowance)
        room = equity * (gross_cap_pct / 100.0) - gross_exposure
        small = self.cfg.is_small_account(equity)

        def _affordable_fallback() -> RiskDecision | None:
            """Buy whole shares with idle cash when risk-sizing rounds to zero."""
            if not small or cash is None or cash < self.cfg.small_acct_min_cash_deploy:
                return None
            # Spend within whatever's most limiting: cash on hand, exposure room,
            # and single-name concentration cap. Never use leverage.
            budget = min(cash, max_notional)
            if room > 0:
                budget = min(budget, room)
            shares = int(budget / entry)
            if shares < 1:
                return None
            return RiskDecision(
                approved=True, reason="Approved (idle-cash affordable buy).",
                qty=float(shares), dollar_risk=shares * risk_per_share,
                notional=shares * entry,
            )

        if room <= 0:
            fb = _affordable_fallback()
            return fb if fb else RiskDecision(False, "No exposure room left under gross limit.")
        if qty * entry > room:
            qty = room / entry

        qty = float(int(qty))  # whole shares
        if qty < 1:
            fb = _affordable_fallback()
            return fb if fb else RiskDecision(False, "Sized below 1 share after risk limits.")

        return RiskDecision(
            approved=True, reason="Approved.",
            qty=qty,
            dollar_risk=qty * risk_per_share,
            notional=qty * entry,
        )

    def size_equity_notional(self, *, equity: float, entry: float, stop: float,
                             open_positions: int, gross_exposure: float,
                             conviction: float = 0.0, edge: float | None = None,
                             cash: float | None = None) -> RiskDecision:
        """
        Size a FRACTIONAL-share equity trade as a dollar notional, so the loss if
        the stop is hit equals a conviction-scaled % of equity. This lets a small
        account take a properly risk-sized position in any stock regardless of share
        price. Clamped by concentration, gross-exposure room, and available cash.
        Returns notional (dollars to buy); the protective stop is managed in software
        since fractional orders can't be bracketed.
        """
        if entry <= 0 or stop <= 0:
            return RiskDecision(False, "Invalid entry/stop price.")
        if stop >= entry:
            return RiskDecision(False, "Stop must be below entry for a long.")

        exceptional = edge is not None and edge >= self.cfg.bypass_edge
        max_pos = self.cfg.max_positions_hard if exceptional else self.cfg.max_open_positions
        gross_cap_pct = (self.cfg.bypass_gross_exposure_pct if exceptional
                         else self.cfg.max_gross_exposure_pct)
        if open_positions >= max_pos:
            return RiskDecision(False, f"At max open positions ({max_pos}).")

        risk_pct = self.cfg.scaled_pct(
            self.cfg.equity_risk_base_pct, self.cfg.equity_risk_max_pct, conviction)
        dollar_risk_budget = equity * (risk_pct / 100.0)
        stop_fraction = (entry - stop) / entry            # % drop to the stop
        notional = dollar_risk_budget / stop_fraction     # loss at stop = budget

        # Concentration clamp (max % of equity in one name)
        notional = min(notional, equity * (self.cfg.max_position_pct / 100.0))
        # Gross-exposure clamp
        room = equity * (gross_cap_pct / 100.0) - gross_exposure
        if room <= 0:
            return RiskDecision(False, "No exposure room left under gross limit.")
        notional = min(notional, room)
        # Cash clamp (no leverage)
        if cash is not None:
            notional = min(notional, cash)

        # Position floor (percentage-gains mandate): a token-sized position
        # can't produce a meaningful % gain on the account. When the risk-based
        # size comes out below min_position_pct of equity (very wide stops),
        # lift it to the floor — but never past the concentration cap, the
        # exposure room, or available cash. The reported dollar_risk below is
        # computed from the FINAL notional, so the true risk stays visible.
        floor = equity * (self.cfg.min_position_pct / 100.0)
        if notional < floor:
            lifted = min(floor, equity * (self.cfg.max_position_pct / 100.0), room)
            if cash is not None:
                lifted = min(lifted, cash)
            notional = max(notional, lifted)

        notional = float(int(notional * 100) / 100.0)     # round down to cents
        if notional < 1.0:                                # Alpaca min notional is $1
            return RiskDecision(False, "Sized below $1 notional after risk limits.")

        return RiskDecision(
            approved=True, reason="Approved (fractional).",
            qty=notional / entry,
            dollar_risk=notional * stop_fraction,
            notional=notional,
        )

    def size_options_trade(self, *, equity: float, contract_price: float,
                           open_positions: int, conviction: float = 0.0,
                           edge: float | None = None, dte: int | None = None,
                           cash: float | None = None) -> RiskDecision:
        """
        Size a long (defined-risk) options trade. Max loss = premium paid. cost per
        contract = contract_price * 100. A "great play" (edge >= bypass_edge) may
        exceed the normal position count.

        Small-account policy (spread): on a sub-PDT account, a high-conviction option
        (conviction >= small_acct_option_min_conviction) is capped at
        small_acct_option_spread_pct of equity and sized against available cash, so
        the account spreads across the top few names instead of going all-in. The
        90% all-in ceiling is RESERVED for a rare near-dated exceptional idea (edge
        overflow AND near-dated) — it does not trigger on ordinary high conviction.
        """
        if contract_price <= 0:
            return RiskDecision(False, "Invalid option price.")
        is_great = edge is not None and edge >= self.cfg.bypass_edge
        max_pos = self.cfg.max_positions_hard if is_great else self.cfg.max_open_positions
        if open_positions >= max_pos:
            return RiskDecision(False, f"At max open positions ({max_pos}).")

        cost_per_contract = contract_price * 100.0
        small = self.cfg.is_small_account(equity)

        if small and conviction >= self.cfg.small_acct_option_min_conviction:
            near_dated = dte is not None and dte <= self.cfg.small_acct_option_neardate_dte
            exceptional = is_great and near_dated   # the only path to the 90% ceiling
            cap_pct = (self.cfg.small_acct_option_max_pct if exceptional
                       else self.cfg.small_acct_option_spread_pct)
            budget = equity * (cap_pct / 100.0)
            if cash is not None:
                budget = min(budget, cash)            # cash-aware: never overcommit
            contracts = float(int(budget / cost_per_contract))
            # For a reserved exceptional idea, take at least one contract if it fits
            # in cash and the 90% ceiling — the "near-dated one I really like" case.
            if (contracts < 1 and exceptional and cost_per_contract <= equity *
                    (self.cfg.small_acct_option_max_pct / 100.0)
                    and (cash is None or cost_per_contract <= cash)):
                contracts = 1.0
            # Whole-contract tolerance: don't drop a top idea just because a single
            # contract sits slightly over the spread cap (e.g. 32% vs 30%). Allow one
            # contract up to 1.3x the cap if it fits in cash.
            if contracts < 1 and not exceptional:
                tol = equity * (self.cfg.small_acct_option_spread_pct * 1.3 / 100.0)
                if cost_per_contract <= tol and (cash is None or cost_per_contract <= cash):
                    contracts = 1.0
        else:
            prem_pct = self.cfg.scaled_pct(
                self.cfg.options_premium_base_pct, self.cfg.options_premium_max_pct, conviction)
            budget = equity * (prem_pct / 100.0)
            if cash is not None:
                budget = min(budget, cash)
            contracts = float(int(budget / cost_per_contract))
        if contracts < 1:
            return RiskDecision(False, "Premium too large for one contract under risk cap.")

        notional = contracts * cost_per_contract
        return RiskDecision(
            approved=True, reason="Approved.",
            qty=contracts,
            dollar_risk=notional,   # max loss on a long option = premium
            notional=notional,
        )
