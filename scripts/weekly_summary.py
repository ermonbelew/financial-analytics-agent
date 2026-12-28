#!/usr/bin/env python3
"""
Generate the weekly performance summary and text it to you.

Run manually any time, or let the Friday-afternoon schedule fire it:
    python scripts/weekly_summary.py
"""

from __future__ import annotations

import sys
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from daytrader.weekly import build_weekly_report  # noqa: E402
from daytrader.texter import send_report_text, text_configured  # noqa: E402


def main() -> int:
    print("Building weekly performance summary...\n")
    try:
        _, path, meta = build_weekly_report()
    except Exception as e:
        print(f"[FAIL] Could not build weekly summary:\n{e}")
        return 1

    print(meta["sms"])
    print(f"\n[OK] Saved to: {path}")
    try:
        webbrowser.open(path.as_uri())
    except Exception:
        pass
    if text_configured():
        send_report_text(meta["sms"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
