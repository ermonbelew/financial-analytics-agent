#!/usr/bin/env python3
"""
Quick iMessage test — sends a one-line test text, nothing else.

Run:  python3 scripts/test_text.py

Use this to sort out the macOS Messages permission without waiting for the
full report. The FIRST run will trigger a 'Terminal wants to control Messages'
popup — click OK, then run it again.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from daytrader.texter import text_configured, send_report_text  # noqa: E402


def main() -> int:
    if not text_configured():
        print("[x] Texting not enabled. Set TEXT_ENABLED=true and TEXT_TO=+1... in .env")
        return 1
    print("Sending a test text (approve the Messages popup if it appears)...")
    ok = send_report_text("✅ Day Trade Agent test text — if you got this, texting works.")
    print("Done." if ok else "Failed — see the message above.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
