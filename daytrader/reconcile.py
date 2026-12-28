"""
Exit-tracking / reconciliation.

The agent logs every OPEN. This module detects when those positions have CLOSED
(stop or target filled, or manually exited) and logs a matching CLOSE with the
realized P&L and R multiple (profit/loss as a multiple of the dollar risked).

How it works each cycle:
  - read all opens from the trade log that don't yet have a close
  - if the symbol is no longer in current positions, it closed
  - find the closing sell fill price from Alpaca's closed orders
  - compute realized P&L + R, and log a "close" event

Note: equity trades use bracket orders (auto stop/target), so they close and get
captured automatically. Long options currently have no auto-exit, so they're
captured only when they expire or you close them manually.
"""

from __future__ import annotations

from .broker import Broker
from .tradelog import read_trades, log_trade


def _latest_sell_fill(closed_orders: list[dict], symbol: str) -> float | None:
    """Most recent filled SELL price for a symbol among closed orders."""
    candidates = [
        o for o in closed_orders
        if o.get("symbol") == symbol
        and "sell" in str(o.get("side", "")).lower()
        and o.get("filled_avg_price")
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda o: str(o.get("submitted_at", "")), reverse=True)
    return float(candidates[0]["filled_avg_price"])


def reconcile_closed(broker: Broker | None = None) -> list[dict]:
    """Detect and log newly-closed trades. Returns the list of close records."""
    broker = broker or Broker()

    trades = read_trades()
    opens = [t for t in trades if t.get("event") in ("open", "open_option")]
    closed_ids = {t.get("open_order_id") for t in trades if t.get("event") == "close"}

    try:
        held = {p["symbol"] for p in broker.get_positions()}
    except Exception:
        return []
    try:
        closed_orders = broker.get_orders(status="closed")
    except Exception:
        closed_orders = []

    results: list[dict] = []
    for o in opens:
        oid = o.get("order_id")
        if not oid or oid in closed_ids:
            continue

        is_option = o.get("event") == "open_option"
        symbol = o.get("option_symbol") if is_option else o.get("ticker")
        if not symbol or symbol in held:
            continue  # still open

        exit_price = _latest_sell_fill(closed_orders, symbol)
        if exit_price is None:
            continue  # can't price the exit yet; try again next cycle

        if is_option:
            entry = float(o.get("premium") or 0)
            qty = float(o.get("contracts") or 0)
            risk = float(o.get("max_loss") or 0)
            pl = (exit_price - entry) * 100.0 * qty
        else:
            entry = float(o.get("entry") or 0)
            qty = float(o.get("qty") or 0)
            risk = float(o.get("dollar_risk") or 0)
            # Staged exits (2026-08) can close a position across several sell
            # fills at different prices; sum every sell fill since the open.
            opened_at = str(o.get("timestamp") or "")
            sells = [
                so for so in closed_orders
                if so.get("symbol") == symbol
                and "sell" in str(so.get("side", "")).lower()
                and so.get("filled_avg_price") and so.get("filled_qty")
                and str(so.get("submitted_at", "")) >= opened_at
            ]
            filled = sum(float(so["filled_qty"]) for so in sells)
            if sells and filled > 0:
                proceeds = sum(float(so["filled_avg_price"]) * float(so["filled_qty"])
                               for so in sells)
                exit_price = proceeds / filled     # volume-weighted exit
                pl = proceeds - entry * filled
            else:
                pl = (exit_price - entry) * qty

        r_mult = (pl / risk) if risk else 0.0
        rec = {
            "event": "close",
            "ticker": o.get("ticker"),
            "kind": "option" if is_option else "equity",
            "setup": o.get("setup") or "",
            "open_order_id": oid,
            "entry": round(entry, 4),
            "exit": round(exit_price, 4),
            "realized_pl": round(pl, 2),
            "R": round(r_mult, 2),
            "win": pl > 0,
        }
        log_trade(rec)
        results.append(rec)
    return results
