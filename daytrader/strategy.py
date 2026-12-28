"""
Decision engine — turns classified SETUPS into ranked, actionable trade ideas.

2026-08 overhaul (Ermon mandate): no trade exists without a named setup. The
old flow scored momentum and bought at whatever the market price was; journal
data (76 trades) showed that bought extended names late, hit 0 targets, and
made high conviction ANTI-predictive. The new flow:

  raw history -> setups.detect_setup() -> named setup with entry ZONE,
  structure stop, staged targets -> research blend (small) -> chase guard
  (price must be INSIDE the zone right now) -> ranked ideas.

This module only *decides*; risk sizing and execution stay separate.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .setups import Setup, detect_setup
from .signals import Signal

# Liquidity/price guards (unchanged intent from the catalyst mandate)
MIN_PRICE = 2.0            # below $2 is penny/pump territory
MIN_PRICE_SOFT = 3.0       # $2-$3 only on a high-quality setup
MIN_PRICE_OVERRIDE_Q = 72.0
MIN_DOLLAR_VOL = 5_000_000 # 20d avg dollar volume floor

# Research blend weights — HALVED from the old engine. Journal evidence: the
# old stacked blend pushed conviction to 95-100 on late-stage crowded names
# (13% win rate). Technical structure decides; research only nudges.
W_NEWS, W_ANALYST, W_SOCIAL = 5.0, 3.0, 2.0


@dataclass
class TradeIdea:
    ticker: str
    kind: str                 # "equity"
    side: str                 # "long"
    entry: float              # reference entry (zone midpoint)
    stop: float
    target: float             # = t2 (back-compat for sizing/report code)
    conviction: float         # 0-100 — setup quality, research-nudged
    edge: float = 0.0         # unclamped total (great-play bypass threshold)
    atr_pct: float = 0.0
    thesis: list[str] = field(default_factory=list)
    # --- setup-native fields ---
    setup: str = ""           # setup category name
    entry_lo: float = 0.0     # entry zone
    entry_hi: float = 0.0
    t1: float = 0.0
    t2: float = 0.0
    runner: float = 0.0
    max_hold_days: int = 5
    expected_hold: str = ""

    @property
    def reward_risk(self) -> float:
        risk = self.entry - self.stop
        return (self.target - self.entry) / risk if risk > 0 else 0.0

    @property
    def rank_score(self) -> float:
        """
        Rank by setup quality with a small volatility tilt (same edge on a name
        that moves is worth more in %). No price-tier tilt and no 52wk-high
        bonus any more — both were journal-confirmed value subtractors.
        """
        tilt = 1.0 + min(self.atr_pct, 10.0) / 50.0
        return self.conviction * tilt


def idea_from_setup(sig: Signal, setup: Setup) -> TradeIdea | None:
    """Build a trade idea from a detected setup (quality/liquidity-guarded)."""
    if setup is None or sig.price <= 0:
        return None
    if sig.price < MIN_PRICE:
        return None
    if sig.price < MIN_PRICE_SOFT and setup.quality < MIN_PRICE_OVERRIDE_Q:
        return None
    if 0 < sig.dollar_vol < MIN_DOLLAR_VOL:
        return None

    mid = round((setup.entry_lo + setup.entry_hi) / 2.0, 2)
    if setup.stop >= mid:
        return None
    return TradeIdea(
        ticker=setup.ticker, kind="equity", side="long",
        entry=mid, stop=setup.stop, target=setup.t2,
        conviction=setup.quality, edge=setup.quality,
        atr_pct=(setup.atr / sig.price * 100.0) if sig.price else 0.0,
        thesis=setup.thesis(),
        setup=setup.name, entry_lo=setup.entry_lo, entry_hi=setup.entry_hi,
        t1=setup.t1, t2=setup.t2, runner=setup.runner,
        max_hold_days=setup.max_hold_days, expected_hold=setup.expected_hold,
    )


def apply_research(idea: TradeIdea, research) -> TradeIdea:
    """
    Blend research into conviction — deliberately small. A catalyst can promote
    a good setup; it can no longer manufacture conviction on its own.
    """
    conv = idea.conviction
    conv += (research.news_score or 0.0) * W_NEWS
    conv += (research.analyst_score or 0.0) * W_ANALYST
    conv += (research.social_score or 0.0) * W_SOCIAL
    if research.earnings_flag == "imminent":
        conv -= 15                       # binary event risk before entry: bigger haircut
        idea.thesis.append("WARNING: earnings imminent — event risk haircut applied")
    idea.edge = conv
    idea.conviction = max(0.0, min(100.0, conv))
    idea.thesis.extend(research.notes)
    return idea


def chase_guard(idea: TradeIdea, live_price: float | None) -> tuple[bool, str]:
    """
    Final pre-entry interrogation. Returns (ok, reason_if_not).
    'I would rather miss a trade than enter after the move has happened.'
    """
    p = live_price if live_price and live_price > 0 else None
    if p is None:
        return True, ""
    if p > idea.entry_hi:
        return False, (f"price {p:.2f} above entry zone hi {idea.entry_hi:.2f} — "
                       "not chasing; will re-check next cycle")
    if p < idea.stop:
        return False, f"price {p:.2f} already below invalidation {idea.stop:.2f}"
    if p < idea.entry_lo:
        return False, (f"price {p:.2f} below entry zone lo {idea.entry_lo:.2f} — "
                       "setup not triggered yet")
    return True, ""


def generate_ideas(history: dict, signals: list[Signal], *,
                   min_quality: float = 65.0, max_ideas: int = 5,
                   exclude: set[str] | None = None) -> list[TradeIdea]:
    """
    Detect setups across the candidate set and rank them. `history` maps
    ticker -> daily OHLCV DataFrame; `signals` supplies liquidity/price data.
    Returning FEW or ZERO ideas is normal — no setup means no trade.
    """
    exclude = exclude or set()
    by_ticker = {s.ticker: s for s in signals}
    ideas: list[TradeIdea] = []
    for ticker, df in history.items():
        if ticker in exclude:
            continue
        sig = by_ticker.get(ticker)
        if sig is None:
            continue
        setup = detect_setup(ticker, df)
        if setup is None or setup.quality < min_quality:
            continue
        idea = idea_from_setup(sig, setup)
        if idea:
            ideas.append(idea)
    ideas.sort(key=lambda i: i.rank_score, reverse=True)
    return ideas[:max_ideas]
