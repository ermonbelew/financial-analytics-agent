"""
Setup classification engine — the heart of the 2026-08 methodology overhaul.

Every trade must belong to a NAMED SETUP with explicit criteria, an entry ZONE
(not "whatever the price is right now"), a structure-based stop, staged targets
(T1 / T2 / runner), and an expected holding period. If price is outside the
entry zone, the trade is NOT taken — missing a trade is acceptable; chasing is
not (Ermon 2026-08-10 mandate).

Why this exists (journal evidence through 2026-08-07, 76 closed trades):
  - 0 trades ever hit their 2R target; stops were 6%+ wide so targets sat
    12%+ away — structurally unreachable within the holding period.
  - "Near 52-week high" was the WORST-performing signal (14% WR, -0.44R).
  - Max-conviction trades (95-100) won 13% vs 39% for the 75-85 band: the old
    score stacked momentum on momentum and systematically bought extended.
  - Conclusion: entries must be structure-aware (breakout level, pullback
    support, defined risk) instead of momentum-score-at-market-price.

Setups detected (long only, from daily OHLCV):
  momentum_breakout   — fresh break of a 20d base high on expanding volume,
                        entry near the breakout level (not extended past it).
  pullback            — established uptrend, orderly 2-5 day pullback into the
                        rising 20d MA zone on contracting volume (the ONDS
                        $8→$7 re-entry pattern).
  support_bounce      — test and hold of a defined swing-low / 50d support with
                        a reversal bar.
  hv_continuation     — big volume thrust 1-4 days ago, then tight range
                        contraction holding the gains; entry on the continuation.
  reversal            — deeply oversold washout with a confirmed reversal bar
                        (close back above prior high). Strict, half size.
  swing               — multi-day base breakout in a strong weekly trend,
                        3-10 day horizon, wider stop, smaller size.
  (catalyst-driven ideas arrive via the movers screen + news research and are
   then REQUIRED to also qualify as one of the technical setups above — a
   catalyst with no tradeable structure is watch-only.)

NOTE ON DATA GRANULARITY: the agent runs on daily OHLCV (yfinance). True
intraday VWAP isn't available, so intraday anchors are proxied with daily
structure: EMA9/SMA20 stand in for the developing mean, prior-day high/low and
breakout levels stand in for intraday reference levels. If a minute-bar data
source is added later, VWAP checks slot into `_chase_guard` and zone logic.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd


# ---------------------------------------------------------------------------
# Tunables (kept in one place; journal reviews adjust these with evidence)
# ---------------------------------------------------------------------------
MAX_EXT_ATR = 1.25        # entry may not sit more than this many ATRs above SMA20
BREAKOUT_MAX_PAST = 0.5   # ...or this many ATRs above the breakout level itself
STOP_BUFFER_ATR = 0.35    # structure stop = level - this * ATR (noise room)
MIN_RR_T2 = 1.8           # T2 must offer at least this reward:risk
VOL_CONFIRM = 1.4         # volume expansion multiple that "confirms"
VOL_QUIET = 0.85          # pullback volume should contract below this multiple


@dataclass
class Setup:
    ticker: str
    name: str                 # setup category
    quality: float            # 0-100 checklist-driven score
    price: float              # last close when detected
    entry_lo: float           # entry ZONE — orders only inside [lo, hi]
    entry_hi: float
    stop: float               # structure-based invalidation
    t1: float                 # first scale-out target
    t2: float                 # second target
    runner: float             # stretch target for the remaining piece
    atr: float                # dollar ATR(14) at detection
    expected_hold: str        # "1-3d" | "2-5d" | "3-10d"
    max_hold_days: int        # time-stop: exit if no progress by then
    checklist: list[str] = field(default_factory=list)   # criteria that PASSED
    warnings: list[str] = field(default_factory=list)    # answered red-team questions

    @property
    def rr_t2(self) -> float:
        mid = (self.entry_lo + self.entry_hi) / 2.0
        risk = mid - self.stop
        return (self.t2 - mid) / risk if risk > 0 else 0.0

    def in_zone(self, price: float) -> bool:
        return self.entry_lo <= price <= self.entry_hi

    def thesis(self) -> list[str]:
        """Structured thesis — every mandated element, human-readable."""
        mid = (self.entry_lo + self.entry_hi) / 2.0
        risk = mid - self.stop
        return [
            f"SETUP: {self.name} (quality {self.quality:.0f}/100)",
            f"ENTRY ZONE: {self.entry_lo:.2f}-{self.entry_hi:.2f} "
            f"(no chasing above {self.entry_hi:.2f})",
            f"INVALIDATION: {self.stop:.2f} (structure - {STOP_BUFFER_ATR}xATR; "
            f"risk/share ${risk:.2f})",
            f"TARGETS: T1 {self.t1:.2f} (scale 40%, stop->BE) | T2 {self.t2:.2f} "
            f"(scale 30%, trail) | runner {self.runner:.2f}",
            f"R:R to T2: {self.rr_t2:.1f}",
            f"HOLD: {self.expected_hold}, time-stop {self.max_hold_days}d if <0.5R progress",
            "WHY THIS ONE: " + "; ".join(self.checklist[:5]),
        ] + ([f"RISKS: {'; '.join(self.warnings)}"] if self.warnings else [])


# ---------------------------------------------------------------------------
# Indicator helpers (daily OHLCV in, floats out)
# ---------------------------------------------------------------------------

def _frame(df: pd.DataFrame) -> dict | None:
    """Extract the indicator bundle every detector needs. None if insufficient."""
    if df is None or len(df) < 60:
        return None
    c = df["Close"].astype(float)
    h = df["High"].astype(float)
    l = df["Low"].astype(float)
    v = df["Volume"].astype(float)
    price = float(c.iloc[-1])
    if price <= 0:
        return None

    prev_c = c.shift(1)
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    atr = float(tr.rolling(14).mean().iloc[-1])
    if not np.isfinite(atr) or atr <= 0:
        return None

    sma20 = float(c.rolling(20).mean().iloc[-1])
    sma50 = float(c.rolling(50).mean().iloc[-1])
    sma200 = float(c.rolling(200).mean().iloc[-1]) if len(c) >= 200 else float("nan")
    ema9 = float(c.ewm(span=9).mean().iloc[-1])

    vol20 = float(v.rolling(20).mean().iloc[-1])
    vol_ratio = float(v.iloc[-1] / vol20) if vol20 > 0 else 1.0

    # 20d high excluding today (the base ceiling a breakout must clear)
    hi20_prior = float(h.iloc[-21:-1].max())
    lo10 = float(l.iloc[-10:].min())
    # most recent swing low over ~15 sessions (support anchor)
    swing_lo = float(l.iloc[-15:].min())
    # swing high of the last month (for retrace measurement)
    swing_hi = float(h.iloc[-21:].max())

    delta = c.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi_series = 100 - 100 / (1 + rs)
    rsi = float(rsi_series.iloc[-1]) if pd.notna(rsi_series.iloc[-1]) else 50.0

    ret_1m = (price / float(c.iloc[-21]) - 1) * 100 if len(c) > 21 else 0.0

    return dict(c=c, h=h, l=l, v=v, price=price, atr=atr, sma20=sma20,
                sma50=sma50, sma200=sma200, ema9=ema9, vol20=vol20,
                vol_ratio=vol_ratio, hi20_prior=hi20_prior, lo10=lo10,
                swing_lo=swing_lo, swing_hi=swing_hi, rsi=rsi, ret_1m=ret_1m,
                today_up=float(c.iloc[-1] / c.iloc[-2] - 1) * 100 if len(c) > 1 else 0.0)


def _uptrend(f: dict) -> bool:
    if np.isfinite(f["sma200"]):
        return f["price"] > f["sma50"] > f["sma200"]
    return f["price"] > f["sma50"] > f["sma20"] * 0.9  # young listings: 50d rising proxy


def _extension_atr(f: dict) -> float:
    """How many ATRs the price sits above its 20d mean. The chase metric."""
    return (f["price"] - f["sma20"]) / f["atr"]


def _targets(entry_mid: float, stop: float, atr: float,
             resistance: float | None = None) -> tuple[float, float, float]:
    """
    Staged targets from measured structure, not a fixed multiple:
      T1 = +1R (pays for the trade, funds the free ride)
      T2 = +2R, pulled UNDER overhead resistance when a REAL ceiling sits
           closer (never target through a ceiling — journal: 2R-blind targets
           hit 0/76). A ceiling that would drag T2 below ~+1.5R isn't treated
           as a target ceiling — that situation should fail the R:R gate
           instead, killing the trade rather than shrinking the win.
      runner = +3.5R, capped at the ceiling when one exists.
    """
    risk = entry_mid - stop
    t1 = entry_mid + risk
    t2 = entry_mid + 2.0 * risk
    run = entry_mid + 3.5 * risk
    if resistance and resistance > entry_mid:
        ceiling = resistance * 0.995
        if ceiling >= t1 + 0.5 * risk:      # a real but reachable ceiling
            t2 = min(t2, ceiling)
        run = min(run, max(ceiling, t2))
    return round(t1, 2), round(t2, 2), round(run, 2)


def _overhead_resistance(f: dict) -> float | None:
    """
    Nearest meaningful ceiling above price: the 3-month high EXCLUDING today's
    bar (a fresh breakout's own high is not resistance), and only if it sits
    far enough above price (> 1 ATR) to matter as a target ceiling.
    """
    h = f["h"].iloc[:-1]
    if len(h) == 0:
        return None
    hi3m = float(h.iloc[-63:].max()) if len(h) >= 63 else float(h.max())
    if hi3m > f["price"] + 1.0 * f["atr"]:
        return hi3m
    return None  # at/near the highs — blue sky, no nearby ceiling


# ---------------------------------------------------------------------------
# Detectors — each returns Setup or None. Criteria are explicit and logged.
# ---------------------------------------------------------------------------

def _momentum_breakout(t: str, f: dict) -> Setup | None:
    level = f["hi20_prior"]
    broke_today = f["price"] > level and float(f["c"].iloc[-2]) <= level
    if not broke_today:
        return None
    checklist, warn = [], []
    if f["vol_ratio"] < VOL_CONFIRM:
        return None  # a breakout without volume is a fade risk, not a setup
    checklist.append(f"Broke 20d base high {level:.2f} today on {f['vol_ratio']:.1f}x volume")
    past = (f["price"] - level) / f["atr"]
    if past > BREAKOUT_MAX_PAST:
        return None  # already extended past the level — missed it, don't chase
    checklist.append(f"Still within {BREAKOUT_MAX_PAST} ATR of the level (not chasing)")
    if not _uptrend(f):
        warn.append("Breakout against the higher-timeframe trend")
    else:
        checklist.append("Higher-timeframe uptrend aligned (price > 50d > 200d)")
    if f["rsi"] >= 83:
        warn.append(f"RSI {f['rsi']:.0f} very hot — expect shakeouts")

    entry_lo = round(level * 0.999, 2)                    # retest of the level
    entry_hi = round(level + BREAKOUT_MAX_PAST * f["atr"], 2)
    stop = round(level - STOP_BUFFER_ATR * f["atr"], 2)   # back inside base = failed
    mid = (entry_lo + entry_hi) / 2
    t1, t2, run = _targets(mid, stop, f["atr"], _overhead_resistance(f))

    q = 70.0 + min(f["vol_ratio"] - VOL_CONFIRM, 2.0) * 6 \
        + (6 if _uptrend(f) else -8) - len(warn) * 5
    return Setup(t, "momentum_breakout", _q(q), f["price"], entry_lo, entry_hi,
                 stop, t1, t2, run, f["atr"], "1-3d", 3, checklist, warn)


def _pullback(t: str, f: dict) -> Setup | None:
    if not _uptrend(f) or f["ret_1m"] < 5:
        return None
    checklist, warn = [], []
    checklist.append(f"Uptrend intact, +{f['ret_1m']:.0f}% over 1mo before the dip")
    # Price pulled into the rising 20d zone but holds above deeper support
    dist = (f["price"] - f["sma20"]) / f["atr"]
    if not (-0.75 <= dist <= 0.75):
        return None
    checklist.append(f"Price at the 20d MA zone ({dist:+.2f} ATR from SMA20)")
    # Orderly, shallow retrace of the last swing (not a breakdown)
    swing_range = f["swing_hi"] - f["swing_lo"]
    if swing_range <= 0:
        return None
    retrace = (f["swing_hi"] - f["price"]) / swing_range
    if retrace > 0.65:
        return None  # gave back too much — that's a broken trend, not a pullback
    checklist.append(f"Retraced {retrace * 100:.0f}% of the swing (shallow = healthy)")
    if f["vol_ratio"] <= VOL_QUIET:
        checklist.append(f"Pullback volume contracting ({f['vol_ratio']:.2f}x) — no distribution")
    else:
        warn.append(f"Pullback volume {f['vol_ratio']:.2f}x avg — some real selling")
    if f["rsi"] > 65:
        return None  # hasn't actually reset

    entry_lo = round(f["sma20"] - 0.5 * f["atr"], 2)
    entry_hi = round(f["sma20"] + 0.75 * f["atr"], 2)
    stop = round(min(f["lo10"], f["sma20"] - 1.2 * f["atr"]) - STOP_BUFFER_ATR * f["atr"] * 0.5, 2)
    mid = (entry_lo + entry_hi) / 2
    t1, t2, run = _targets(mid, stop, f["atr"], f["swing_hi"] if f["swing_hi"] > mid else None)

    q = 72.0 + (6 if f["vol_ratio"] <= VOL_QUIET else 0) \
        + (5 if retrace <= 0.5 else 0) - len(warn) * 5
    return Setup(t, "pullback", _q(q), f["price"], entry_lo, entry_hi,
                 stop, t1, t2, run, f["atr"], "2-5d", 5, checklist, warn)


def _support_bounce(t: str, f: dict) -> Setup | None:
    support = max(f["swing_lo"], f["sma50"]) if f["price"] > f["sma50"] else f["swing_lo"]
    near = (f["price"] - support) / f["atr"]
    if not (0 <= near <= 1.0):
        return None
    # Reversal bar: today closed up, above yesterday's high, after testing support
    lo_today = float(f["l"].iloc[-1])
    prev_hi = float(f["h"].iloc[-2])
    tested = lo_today <= support * 1.01
    reversed_up = f["price"] > prev_hi and f["today_up"] > 0
    if not (tested and reversed_up):
        return None
    checklist = [
        f"Tested support {support:.2f} (day low {lo_today:.2f}) and reclaimed above "
        f"prior-day high {prev_hi:.2f}",
    ]
    warn = []
    if f["vol_ratio"] >= 1.2:
        checklist.append(f"Reversal on {f['vol_ratio']:.1f}x volume (buyers defended)")
    else:
        warn.append("Bounce volume unremarkable — weaker hands defended")
    if np.isfinite(f["sma200"]) and f["price"] < f["sma200"]:
        warn.append("Below the 200d — counter-trend bounce, keep expectations modest")

    entry_lo = round(support, 2)
    entry_hi = round(f["price"] + 0.25 * f["atr"], 2)
    stop = round(support - STOP_BUFFER_ATR * f["atr"] - 0.35 * f["atr"], 2)
    mid = (entry_lo + entry_hi) / 2
    t1, t2, run = _targets(mid, stop, f["atr"], _overhead_resistance(f))

    q = 66.0 + (8 if f["vol_ratio"] >= 1.2 else 0) - len(warn) * 6
    return Setup(t, "support_bounce", _q(q), f["price"], entry_lo, entry_hi,
                 stop, t1, t2, run, f["atr"], "1-3d", 3, checklist, warn)


def _hv_continuation(t: str, f: dict) -> Setup | None:
    # A 2x+ volume up-thrust within the last 4 sessions...
    v, c = f["v"], f["c"]
    vol20 = f["vol20"]
    thrust_idx = None
    for i in range(2, 6):
        if len(v) < i + 1:
            break
        day_vr = float(v.iloc[-i] / vol20) if vol20 > 0 else 0
        day_ret = float(c.iloc[-i] / c.iloc[-i - 1] - 1) * 100
        if day_vr >= 2.0 and day_ret >= 4.0:
            thrust_idx = i
            break
    if thrust_idx is None:
        return None
    thrust_hi = float(f["h"].iloc[-thrust_idx])
    thrust_lo = float(f["l"].iloc[-thrust_idx])
    # ...and price has held the upper half of the thrust bar since (no give-back)
    since_lo = float(f["l"].iloc[-thrust_idx + 1:].min()) if thrust_idx > 1 else f["price"]
    held = since_lo >= (thrust_lo + 0.5 * (thrust_hi - thrust_lo))
    tight = float((f["h"].iloc[-thrust_idx + 1:].max() - since_lo)) < 1.2 * f["atr"] \
        if thrust_idx > 1 else True
    if not (held and tight):
        return None
    checklist = [
        f"{thrust_idx}d ago: +4%+ day on 2x+ volume (institutional footprint)",
        "Holding the upper half of the thrust bar in a tight range (no sellers)",
    ]
    warn = []
    if f["price"] > thrust_hi:
        warn.append("Already above the thrust high — smaller edge, tighter leash")

    entry_lo = round(max(since_lo, thrust_hi - 0.75 * f["atr"]), 2)
    entry_hi = round(thrust_hi + 0.35 * f["atr"], 2)
    stop = round(since_lo - STOP_BUFFER_ATR * f["atr"], 2)
    mid = (entry_lo + entry_hi) / 2
    t1, t2, run = _targets(mid, stop, f["atr"], _overhead_resistance(f))

    q = 71.0 + (5 if _uptrend(f) else 0) - len(warn) * 5
    return Setup(t, "hv_continuation", _q(q), f["price"], entry_lo, entry_hi,
                 stop, t1, t2, run, f["atr"], "1-3d", 4, checklist, warn)


def _reversal(t: str, f: dict) -> Setup | None:
    # Strict: deep washout + hard reversal confirmation. Journal shows blind
    # oversold buys lose (0/2, small n) — so demand real confirmation.
    if f["rsi"] > 32:
        return None
    drop_5d = (f["price"] / float(f["c"].iloc[-6]) - 1) * 100 if len(f["c"]) > 6 else 0
    prev_hi = float(f["h"].iloc[-2])
    confirmed = f["price"] > prev_hi and f["today_up"] > 1.5 and f["vol_ratio"] >= 1.3
    if not confirmed or drop_5d > -8:
        return None
    checklist = [
        f"Washout: RSI {f['rsi']:.0f}, {drop_5d:.0f}% in 5 days",
        f"Confirmed reversal: closed above prior-day high on {f['vol_ratio']:.1f}x volume",
    ]
    warn = ["Counter-trend trade: half size, no averaging down, hard stop"]

    lo_today = float(f["l"].iloc[-1])
    entry_lo = round(f["price"] - 0.4 * f["atr"], 2)
    entry_hi = round(f["price"] + 0.3 * f["atr"], 2)
    stop = round(lo_today - STOP_BUFFER_ATR * f["atr"], 2)
    mid = (entry_lo + entry_hi) / 2
    t1, t2, run = _targets(mid, stop, f["atr"], f["sma20"] if f["sma20"] > mid else None)

    return Setup(t, "reversal", _q(58.0), f["price"], entry_lo, entry_hi,
                 stop, t1, t2, run, f["atr"], "1-3d", 2, checklist, warn)


def _swing(t: str, f: dict) -> Setup | None:
    # Multi-day: strong weekly trend, 3+ week base, breaking out with room.
    if not _uptrend(f) or len(f["c"]) < 80:
        return None
    base_hi = float(f["h"].iloc[-16:-1].max())
    base_lo = float(f["l"].iloc[-16:-1].min())
    base_tight = (base_hi - base_lo) / f["price"] < 0.12
    breaking = f["price"] > base_hi and float(f["c"].iloc[-2]) <= base_hi
    if not (base_tight and breaking and f["vol_ratio"] >= 1.2):
        return None
    checklist = [
        f"3-week base ({(base_hi - base_lo) / f['price'] * 100:.0f}% deep) resolved upward",
        f"Volume {f['vol_ratio']:.1f}x on the break, higher-timeframe trend aligned",
    ]
    warn = []
    ext = _extension_atr(f)
    if ext > 2.0:
        return None
    if f["rsi"] >= 78:
        warn.append(f"RSI {f['rsi']:.0f} — expect a shakeout retest of the base")

    entry_lo = round(base_hi * 0.998, 2)
    entry_hi = round(base_hi + 0.6 * f["atr"], 2)
    stop = round(max(base_lo, base_hi - 2.0 * f["atr"]) - STOP_BUFFER_ATR * f["atr"], 2)
    mid = (entry_lo + entry_hi) / 2
    t1, t2, run = _targets(mid, stop, f["atr"], _overhead_resistance(f))

    q = 68.0 + (6 if f["vol_ratio"] >= 1.6 else 0) - len(warn) * 4
    return Setup(t, "swing", _q(q), f["price"], entry_lo, entry_hi,
                 stop, t1, t2, run, f["atr"], "3-10d", 10, checklist, warn)


def _q(x: float) -> float:
    return float(max(0.0, min(100.0, x)))


_DETECTORS = (_momentum_breakout, _pullback, _hv_continuation,
              _support_bounce, _swing, _reversal)


def detect_setup(ticker: str, df: pd.DataFrame) -> Setup | None:
    """
    Classify the best qualifying setup for a ticker, or None ("no setup" is a
    valid and common answer — doing nothing beats forcing a trade).

    Applies the global chase guard and minimum reward:risk before returning.
    """
    f = _frame(df)
    if f is None:
        return None

    # GLOBAL CHASE GUARD — the single most data-supported rule in the journal:
    # extended names (price far above the 20d mean) were the biggest losers.
    ext = _extension_atr(f)

    best: Setup | None = None
    for det in _DETECTORS:
        try:
            s = det(ticker, f)
        except Exception:
            continue
        if s is None:
            continue
        # Breakout-family setups tolerate more extension (they ARE the move
        # starting); mean-reversion entries must be genuinely unextended.
        limit = 2.0 if s.name in ("momentum_breakout", "swing", "hv_continuation") \
            else MAX_EXT_ATR
        if ext > limit:
            continue
        if s.rr_t2 < MIN_RR_T2:
            continue
        if s.stop >= s.entry_lo:
            continue
        if best is None or s.quality > best.quality:
            best = s
    return best
