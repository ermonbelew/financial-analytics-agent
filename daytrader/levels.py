"""
Position management — staged exits for software-managed equity positions.

2026-08 overhaul. The old manager knew exactly two prices (a stop 6%+ away and
a 2R target that was hit 0 times in 76 trades) and rotation did all the real
exiting. The new manager runs a staged plan per position:

  T1 (+1R):   sell 40%, move stop to breakeven  -> the trade can no longer lose
  T2 (+2R):   sell 30%, trail the rest          -> winner pays 2-3x a loser
  Runner:     remaining ~30% trails at highest-close - 1.75*ATR (chandelier)
              so a real trend keeps paying without a hard ceiling
  Time stop:  if a position hasn't reached +0.5R within its setup's
              max_hold_days, exit — journal: >3d stale holds ran 9% WR, -0.64R.
  Hard stop:  structure invalidation, always live, sells everything.

Also records MFE/MAE (max favorable/adverse excursion, in R) per position each
cycle — the journal uses it to tell "bad thesis" from "bad exit".

PDT guard: a partial sell on the same day as the buy is a day trade. When the
rolling day-trade budget is exhausted, same-day scale-outs are deferred (stop
management still runs; a full stop-out is acceptable — protection > PDT).
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from .tradelog import log_trade

LEVELS_FILE = Path(__file__).resolve().parent.parent / "logs" / "equity_levels.json"

TRAIL_ATR_MULT = 1.75      # chandelier trail distance after T2
T1_SELL_FRAC = 0.40
T2_SELL_FRAC = 0.30        # fraction of ORIGINAL position
TIME_STOP_MIN_R = 0.5      # progress (MFE) required to earn more time
DEFAULT_MAX_HOLD_DAYS = 5


def _load() -> dict:
    try:
        return json.loads(LEVELS_FILE.read_text())
    except Exception:
        return {}


def _save(d: dict) -> None:
    try:
        LEVELS_FILE.parent.mkdir(exist_ok=True)
        LEVELS_FILE.write_text(json.dumps(d, indent=2))
    except Exception:
        pass


def set_level(symbol: str, stop: float, target: float, entry: float | None = None,
              *, t1: float | None = None, t2: float | None = None,
              runner: float | None = None, atr: float | None = None,
              setup: str | None = None, max_hold_days: int | None = None) -> None:
    """Record the full exit plan for a position (back-compat with old callers)."""
    d = _load()
    e = float(entry) if entry else None
    d[symbol] = {
        "entry": round(e, 4) if e else None,
        "stop": round(float(stop), 4),
        "target": round(float(target), 4),          # legacy field = t2
        "t1": round(float(t1), 4) if t1 else round(float(target), 4),
        "t2": round(float(t2), 4) if t2 else round(float(target), 4),
        "runner": round(float(runner), 4) if runner else None,
        "atr": round(float(atr), 4) if atr else None,
        "setup": setup or "",
        "opened": dt.date.today().isoformat(),
        "max_hold_days": int(max_hold_days or DEFAULT_MAX_HOLD_DAYS),
        "init_risk": round(e - float(stop), 4) if e else None,
        "hwm": round(e, 4) if e else None,           # high-water mark (closes)
        "mfe_r": 0.0, "mae_r": 0.0,
        "scaled_t1": False, "scaled_t2": False, "be_moved": False,
    }
    _save(d)


def clear_level(symbol: str) -> None:
    d = _load()
    if symbol in d:
        del d[symbol]
        _save(d)


def get_level(symbol: str) -> dict | None:
    return _load().get(symbol)


def held_days(symbol: str) -> int | None:
    """Calendar days a managed position has been held (for rotation discipline)."""
    lv = _load().get(symbol)
    if not lv or not lv.get("opened"):
        return None
    try:
        opened = dt.date.fromisoformat(lv["opened"])
        return (dt.date.today() - opened).days
    except Exception:
        return None


def position_progress_r(symbol: str) -> float | None:
    """Best progress (MFE in R) a position has shown — rotation input."""
    lv = _load().get(symbol)
    return float(lv.get("mfe_r")) if lv and lv.get("mfe_r") is not None else None


def _is_option_symbol(sym: str) -> bool:
    return any(ch.isdigit() for ch in (sym or ""))


def _sell(broker, sym: str, qty: float, reason: str, price: float, lv: dict,
          closed: list[dict], partial: bool) -> bool:
    try:
        broker.place_market_order(sym, qty, side="sell")
    except Exception as e:
        log_trade({"event": "equity_exit_error", "ticker": sym, "error": str(e)})
        return False
    r_now = None
    if lv.get("init_risk") and lv.get("entry"):
        r_now = round((price - lv["entry"]) / lv["init_risk"], 2)
    rec = {"event": "scale_out" if partial else "equity_exit", "ticker": sym,
           "reason": reason, "price": round(price, 4), "qty": round(qty, 4),
           "r_at_exit": r_now, "setup": lv.get("setup"),
           "mfe_r": lv.get("mfe_r"), "mae_r": lv.get("mae_r")}
    log_trade(rec)
    closed.append(rec)
    return True


def manage_equity_exits(broker) -> list[dict]:
    """
    Run the staged exit plan for every managed position. Called every cycle.
    Order of checks: hard stop > time stop > T1 scale > T2 scale > trail update.
    """
    levels = _load()
    if not levels:
        return []

    closed: list[dict] = []
    try:
        positions = {p["symbol"]: p for p in broker.get_positions()}
    except Exception:
        return closed

    # PDT budget: same-day partial sells count as day trades.
    day_trades_left = None
    try:
        acct = broker.get_account()
        day_trades_left = max(0, 3 - int(getattr(acct, "daytrade_count", 0) or 0))
    except Exception:
        pass
    today = dt.date.today().isoformat()

    changed = False
    for sym, lv in list(levels.items()):
        pos = positions.get(sym)
        if pos is None or _is_option_symbol(sym):
            del levels[sym]
            changed = True
            continue
        price = pos.get("current_price") or 0.0
        if not price:
            continue
        qty_held = abs(pos["qty"])
        entry = lv.get("entry") or price
        risk = lv.get("init_risk") or None

        # ---- excursion tracking (journal input) --------------------------
        if risk:
            r_now = (price - entry) / risk
            lv["mfe_r"] = round(max(lv.get("mfe_r") or 0.0, r_now), 2)
            lv["mae_r"] = round(min(lv.get("mae_r") or 0.0, r_now), 2)
            changed = True
        if price > (lv.get("hwm") or 0):
            lv["hwm"] = round(price, 4)
            changed = True

        stop = lv.get("stop")
        opened_today = lv.get("opened") == today
        can_daytrade = day_trades_left is None or day_trades_left > 0 or not opened_today

        # ---- 1) hard stop (always; protection beats PDT bookkeeping) -----
        if stop and price <= stop:
            reason = "stop" if not lv.get("be_moved") else "trail/BE stop"
            if _sell(broker, sym, qty_held, reason, price, lv, closed, partial=False):
                del levels[sym]
                changed = True
                if opened_today and day_trades_left:
                    day_trades_left -= 1
            continue

        # ---- 2) time stop: stale positions don't get to rot --------------
        try:
            opened = dt.date.fromisoformat(lv.get("opened") or today)
            age = (dt.date.today() - opened).days
        except Exception:
            age = 0
        if (age >= int(lv.get("max_hold_days") or DEFAULT_MAX_HOLD_DAYS)
                and (lv.get("mfe_r") or 0.0) < TIME_STOP_MIN_R and can_daytrade):
            if _sell(broker, sym, qty_held,
                     f"time stop ({age}d, MFE {lv.get('mfe_r')}R < {TIME_STOP_MIN_R}R)",
                     price, lv, closed, partial=False):
                del levels[sym]
                changed = True
            continue

        # ---- 3) T1: bank 40%, stop to breakeven ---------------------------
        t1 = lv.get("t1")
        if t1 and price >= t1 and not lv.get("scaled_t1"):
            if can_daytrade:
                part = qty_held * T1_SELL_FRAC
                if _sell(broker, sym, part, "T1 scale-out (+1R): 40% banked, stop -> BE",
                         price, lv, closed, partial=True):
                    lv["scaled_t1"] = True
                    lv["stop"] = round(max(lv.get("stop") or 0, entry), 4)
                    lv["be_moved"] = True
                    changed = True
                    if opened_today and day_trades_left:
                        day_trades_left -= 1
            else:
                # No day-trade budget: still protect the gain via breakeven stop.
                if not lv.get("be_moved"):
                    lv["stop"] = round(max(lv.get("stop") or 0, entry), 4)
                    lv["be_moved"] = True
                    changed = True
                    log_trade({"event": "note", "ticker": sym,
                               "note": "T1 reached; scale-out deferred (PDT), stop moved to BE"})

        # ---- 4) T2: bank 30% more, trail the runner ----------------------
        t2 = lv.get("t2")
        if t2 and price >= t2 and lv.get("scaled_t1") and not lv.get("scaled_t2"):
            if can_daytrade:
                part = qty_held * (T2_SELL_FRAC / (1.0 - T1_SELL_FRAC))
                if _sell(broker, sym, part, "T2 scale-out (+2R): 30% banked, trailing runner",
                         price, lv, closed, partial=True):
                    lv["scaled_t2"] = True
                    changed = True
                    if opened_today and day_trades_left:
                        day_trades_left -= 1

        # ---- 5) trail: after BE, ratchet stop under the high-water mark --
        atr = lv.get("atr")
        if lv.get("be_moved") and atr:
            trail = round((lv.get("hwm") or price) - TRAIL_ATR_MULT * atr, 4)
            if trail > (lv.get("stop") or 0):
                lv["stop"] = trail
                changed = True

    if changed:
        _save(levels)
    return closed
