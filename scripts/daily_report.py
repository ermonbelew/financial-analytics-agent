#!/usr/bin/env python3
"""
Generate the end-of-day research report (visual HTML one-pager).

Run from the project root (ideally after the US market close, ~4:15pm ET):
    python scripts/daily_report.py

Produces a dated HTML report in reports/, opens it in your browser, and emails
it if email is configured in .env. Places NO trades.
"""

from __future__ import annotations

import sys
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from daytrader.report_html import build_html_report  # noqa: E402
from daytrader.emailer import send_report_email, email_configured  # noqa: E402
from daytrader.texter import send_report_text, text_configured  # noqa: E402


def main() -> int:
    print("Generating daily report — scanning the S&P 500, this takes a minute...\n")
    try:
        html_text, path, meta = build_html_report()
    except Exception as e:
        print(f"[FAIL] Could not build report:\n{e}")
        return 1

    print("Summary:")
    print(f"  {meta['summary']}\n")
    print(f"[OK] Report saved to: {path}")

    # Open in the default browser so you see the nice one-pager immediately.
    try:
        webbrowser.open(path.as_uri())
    except Exception:
        pass

    # Text if configured. Self-contained recap; no attachment (iMessage file
    # delivery to self is unreliable — full report stays saved on the Mac).
    if text_configured():
        send_report_text(meta["sms"])
    else:
        print("[info] Texting not configured — set TEXT_ENABLED/TEXT_TO in .env.")

    # Email if configured.
    if email_configured():
        send_report_email(meta["subject"], html_text, attachment_path=path)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
