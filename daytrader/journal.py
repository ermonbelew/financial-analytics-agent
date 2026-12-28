"""
Trading journal — closes the learn-from-results loop (Ermon 2026-08-10 mandate).

Reads logs/trades.jsonl, pairs opens with closes, and computes performance BY
SETUP: count, win rate, avg win, avg loss, avg R, expectancy. The output feeds
back into position sizing: setups that demonstrate an edge get more capital,
setups that demonstrably lose get cut to half size and then disabled. "Do not
continue using a strategy simply because it sounded good."

Stats are written to logs/journal_stats.json every run and rendered in the
daily report. Run `python -m daytrader.journal` for a console summary.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
TRADES = LOG_DIR / "trades.jsonl"
STATS_FILE = LOG_DIR / "journal_stats.json"

# Sizing feedback thresholds (require a real sample before judging)
MIN_N_JUDGE = 8            # trades needed before a setup's edge is judged
HALF_SIZE_EXP = -0.15      # expectancy (R) below this -> half size
DISABLE_EXP = -0.35        # expectancy (R) below this (n>=12) -> disabled
BOOST_EXP = 0.20           # expectancy (R) above this -> modest size boost


def _events() -> list[dict]:
    out = []
    if not TRADES.exists():
        return out
    for line in TRADES.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def _pair_trades(events: list[dict]) -> list[dict]:
    """Pair open/close events into completed trades (order-id first, ticker fallback)."""
    opens: dict[str, dict] = {}
    by_ticker: dict[str, list[dict]] = {}
    trades = []
    for e in events:
        ev = e.get("event")
        if ev in ("open", "open_ext"):
            oid = e.get("order_id")
            if oid:
                opens[oid] = e
            by_ticker.setdefault(e.get("ticker", "?"), []).append(e)
        elif ev == "close":
            o = opens.get(e.get("open_order_id") or "")
            if o is None:
                cands = by_ticker.get(e.get("ticker", "?"), [])
                o = cands.pop(0) if cands else {}
            trades.append({
                "ticker": e.get("ticker"),
                "setup": (e.get("setup") or o.get("setup")
                          or _infer_setup(o.get("thesis") or [])),
                "opened": o.get("timestamp"),
                "closed": e.get("timestamp"),
                "entry": e.get("entry"), "exit": e.get("exit"),
                "realized_pl": float(e.get("realized_pl") or 0.0),
                "R": float(e.get("R") or 0.0),
                "win": bool(e.get("win")),
                "exit_reason": e.get("reason") or "",
                "mfe_r": e.get("mfe_r"), "mae_r": e.get("mae_r"),
            })
    return trades


def _infer_setup(thesis: list) -> str:
    """Back-classify pre-overhaul trades from their thesis text (best effort)."""
    text = " ".join(str(x) for x in thesis).lower()
    if "setup:" in text:
        return text.split("setup:")[1].split()[0].strip("() ")
    if "volume expansion" in text and "momentum" in text:
        return "legacy_breakout"
    if "52-week high" in text:
        return "legacy_52wk_chase"
    if "oversold" in text:
        return "legacy_oversold"
    if "uptrend" in text:
        return "legacy_trend"
    return "legacy_other"


def compute_stats() -> dict:
    trades = _pair_trades(_events())
    by_setup: dict[str, list[dict]] = {}
    for t in trades:
        by_setup.setdefault(t["setup"] or "unknown", []).append(t)

    stats = {}
    for setup, ts in by_setup.items():
        wins = [t for t in ts if t["win"]]
        losses = [t for t in ts if not t["win"]]
        rs = [t["R"] for t in ts]
        stats[setup] = {
            "n": len(ts),
            "win_rate": round(len(wins) / len(ts) * 100, 1) if ts else 0.0,
            "avg_win": round(sum(t["realized_pl"] for t in wins) / len(wins), 2) if wins else 0.0,
            "avg_loss": round(sum(t["realized_pl"] for t in losses) / len(losses), 2) if losses else 0.0,
            "total_pl": round(sum(t["realized_pl"] for t in ts), 2),
            "avg_r": round(sum(rs) / len(rs), 3) if rs else 0.0,
            "expectancy_r": round(sum(rs) / len(rs), 3) if rs else 0.0,
            "size_multiplier": 1.0,
        }

    # Sizing feedback: judge only with a real sample; legacy buckets are
    # informational (the new setups start fresh at 1.0).
    for setup, s in stats.items():
        if setup.startswith("legacy_") or s["n"] < MIN_N_JUDGE:
            continue
        exp = s["expectancy_r"]
        if exp <= DISABLE_EXP and s["n"] >= 12:
            s["size_multiplier"] = 0.0
        elif exp <= HALF_SIZE_EXP:
            s["size_multiplier"] = 0.5
        elif exp >= BOOST_EXP:
            s["size_multiplier"] = 1.25

    payload = {
        "generated": dt.datetime.now().isoformat(timespec="seconds"),
        "total_trades": len(trades),
        "by_setup": stats,
    }
    try:
        STATS_FILE.write_text(json.dumps(payload, indent=2))
    except Exception:
        pass
    return payload


def size_multiplier(setup: str | None) -> float:
    """Sizing multiplier for a setup from the latest journal stats (1.0 default)."""
    if not setup:
        return 1.0
    try:
        payload = json.loads(STATS_FILE.read_text())
        return float(payload["by_setup"][setup]["size_multiplier"])
    except Exception:
        return 1.0


def recent_exit_tickers(days: int = 3) -> set[str]:
    """
    Tickers exited within the last `days` calendar days — the re-entry COOLDOWN
    set. Journal evidence: churn re-entry (ULCC x8, RELL x7, XRX x6) produced
    pure noise. After any exit, a name must set up fresh before it's eligible.
    """
    cutoff = dt.datetime.now() - dt.timedelta(days=days)
    out: set[str] = set()
    for e in _events():
        if e.get("event") in ("close", "rotate_sell", "equity_exit", "option_exit"):
            try:
                ts = dt.datetime.fromisoformat(str(e.get("timestamp"))[:19])
            except Exception:
                continue
            if ts >= cutoff:
                sym = e.get("ticker") or ""
                base = "".join(ch for ch in sym if ch.isalpha()) or sym
                out.add(base)
    return out


def rotations_today() -> int:
    today = dt.date.today().isoformat()
    return sum(1 for e in _events()
               if e.get("event") == "rotate_sell"
               and str(e.get("timestamp", "")).startswith(today))


def main() -> int:
    p = compute_stats()
    print(f"Journal: {p['total_trades']} closed trades\n")
    rows = sorted(p["by_setup"].items(), key=lambda kv: kv[1]["total_pl"])
    print(f"{'setup':<22}{'n':>4}{'WR%':>7}{'avgR':>8}{'total$':>10}{'size x':>8}")
    for name, s in rows:
        print(f"{name:<22}{s['n']:>4}{s['win_rate']:>7.1f}{s['avg_r']:>8.2f}"
              f"{s['total_pl']:>10.2f}{s['size_multiplier']:>8.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
