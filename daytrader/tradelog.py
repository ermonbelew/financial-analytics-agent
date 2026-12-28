"""
Trade log — an append-only record of every action the agent takes.

Each entry captures what was done and *why* (the thesis/signals), so the daily
report can show a full audit trail and you can review the bot's reasoning.
Stored as JSON lines (one JSON object per line) at logs/trades.jsonl.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = PROJECT_ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)
TRADE_LOG = LOG_DIR / "trades.jsonl"


def log_trade(entry: dict) -> None:
    """Append one trade/action record with a timestamp."""
    record = {"timestamp": dt.datetime.now().isoformat(timespec="seconds"), **entry}
    with TRADE_LOG.open("a") as f:
        f.write(json.dumps(record) + "\n")


def read_trades(since: dt.date | None = None) -> list[dict]:
    """Read all logged trades, optionally only those on/after a given date."""
    if not TRADE_LOG.exists():
        return []
    out = []
    for line in TRADE_LOG.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if since is not None:
            try:
                d = dt.datetime.fromisoformat(rec["timestamp"]).date()
                if d < since:
                    continue
            except Exception:
                pass
        out.append(rec)
    return out


def todays_trades() -> list[dict]:
    return read_trades(since=dt.date.today())
