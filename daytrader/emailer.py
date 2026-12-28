"""
Email delivery via Outlook / Office 365 SMTP.

Sends the daily HTML report to your inbox. Uses standard SMTP so it works
without any third-party connector. Configure via .env:

    EMAIL_ENABLED=true
    SMTP_HOST=smtp.office365.com
    SMTP_PORT=587
    EMAIL_FROM=you@outlook.com
    EMAIL_PASSWORD=your_app_password     # an Outlook APP PASSWORD, not your login
    EMAIL_TO=you@outlook.com             # can be the same address

If EMAIL_ENABLED is not true, sending is skipped silently (in-app delivery
still works). See SETUP.md for how to create an Outlook app password.
"""

from __future__ import annotations

import os
import smtplib
import ssl
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.application import MIMEApplication
from pathlib import Path

from .config import _load_dotenv


def _as_bool(v: str | None, default: bool = False) -> bool:
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "y", "on"}


def email_configured() -> bool:
    _load_dotenv()
    return (
        _as_bool(os.environ.get("EMAIL_ENABLED"))
        and bool(os.environ.get("EMAIL_FROM"))
        and bool(os.environ.get("EMAIL_PASSWORD"))
        and bool(os.environ.get("EMAIL_TO"))
    )


def send_report_email(subject: str, html_body: str,
                      attachment_path: Path | None = None) -> bool:
    """
    Send the report as an HTML email (with optional .html attachment).
    Returns True on success, False if disabled or on error (never raises).
    """
    _load_dotenv()
    if not email_configured():
        print("[email] Skipped — email not enabled/configured in .env.")
        return False

    host = os.environ.get("SMTP_HOST", "smtp.office365.com")
    port = int(os.environ.get("SMTP_PORT", "587"))
    sender = os.environ["EMAIL_FROM"]
    password = os.environ["EMAIL_PASSWORD"]
    recipient = os.environ["EMAIL_TO"]

    msg = MIMEMultipart("mixed")
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = recipient

    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText("Your daily Day Trade Agent report is attached / below. "
                        "View in an HTML-capable client.", "plain"))
    alt.attach(MIMEText(html_body, "html"))
    msg.attach(alt)

    if attachment_path and Path(attachment_path).exists():
        data = Path(attachment_path).read_bytes()
        part = MIMEApplication(data, _subtype="html")
        part.add_header("Content-Disposition", "attachment",
                        filename=Path(attachment_path).name)
        msg.attach(part)

    try:
        context = ssl.create_default_context()
        with smtplib.SMTP(host, port, timeout=30) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(sender, password)
            server.sendmail(sender, [recipient], msg.as_string())
        print(f"[email] Sent report to {recipient}.")
        return True
    except Exception as e:
        print(f"[email] Failed to send: {e}\n"
              "        Check EMAIL_FROM / EMAIL_PASSWORD (app password) and that "
              "SMTP is allowed on your account.")
        return False
