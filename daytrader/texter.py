"""
Text-message delivery via iMessage (macOS Messages app).

Sends a short daily summary to your phone and attaches the full HTML report so
you can tap it open on your iPhone. Uses AppleScript (osascript) — works only
when run on your Mac with Messages signed in. No third-party service or cost.

Configure via .env:
    TEXT_ENABLED=true
    TEXT_TO=+15551234567      # your phone number in +1XXXXXXXXXX form

First run will trigger a one-time macOS prompt to allow controlling Messages —
click OK. If iMessage delivery isn't possible, it fails gracefully (the report
is still saved and shown).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .config import _load_dotenv


def _as_bool(v: str | None, default: bool = False) -> bool:
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "y", "on"}


def text_configured() -> bool:
    _load_dotenv()
    return _as_bool(os.environ.get("TEXT_ENABLED")) and bool(os.environ.get("TEXT_TO"))


def _osascript(script: str, timeout: int = 60) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, text=True, timeout=timeout,
        )
        if proc.returncode == 0:
            return True, proc.stdout.strip()
        return False, (proc.stderr.strip() or "osascript failed")
    except subprocess.TimeoutExpired:
        return False, ("timed out — this usually means the macOS 'allow Terminal to "
                       "control Messages' popup is waiting for approval. Approve it, "
                       "make sure Messages is open and signed in, then re-run.")
    except FileNotFoundError:
        return False, "osascript not found (are you on macOS?)"
    except Exception as e:
        return False, str(e)


def _send_text(phone: str, message: str) -> tuple[bool, str]:
    # Escape backslashes / double quotes for the AppleScript string literal.
    safe = message.replace("\\", "\\\\").replace('"', '\\"')
    # service/buddy form is the most broadly compatible across macOS versions.
    script = f'''
    tell application "Messages"
        set targetService to 1st service whose service type = iMessage
        set targetBuddy to buddy "{phone}" of targetService
        send "{safe}" to targetBuddy
    end tell
    '''
    return _osascript(script)


def _send_attachment(phone: str, file_path: Path) -> tuple[bool, str]:
    posix = str(file_path)
    script = (
        'tell application "Messages"\n'
        '    set targetService to 1st service whose service type = iMessage\n'
        f'    set targetBuddy to buddy "{phone}" of targetService\n'
        f'    send (POSIX file "{posix}") to targetBuddy\n'
        'end tell'
    )
    return _osascript(script)


def send_report_text(message: str, attachment_path: Path | None = None) -> bool:
    """
    Send the daily summary text (and optionally attach the report file).
    Returns True on success; never raises.
    """
    _load_dotenv()
    if not text_configured():
        print("[text] Skipped — texting not enabled/configured in .env.")
        return False

    phone = os.environ["TEXT_TO"].strip()
    ok, err = _send_text(phone, message)
    if not ok:
        print(f"[text] Failed to send message: {err}\n"
              "       Make sure Messages is signed in and you approved the "
              "automation prompt. Phone should be like +15551234567.")
        return False
    print(f"[text] Sent summary to {phone}.")

    if attachment_path and Path(attachment_path).exists():
        ok2, err2 = _send_attachment(phone, Path(attachment_path))
        if ok2:
            print("[text] Sent full report as an attachment.")
        else:
            print(f"[text] Summary sent, but attachment failed: {err2}")
    return True
