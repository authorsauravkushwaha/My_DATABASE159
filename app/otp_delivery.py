"""Explicit OTP delivery. Codes never appear in HTTP responses or application logs."""

import json
import os
import smtplib
import ssl
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

from fastapi import HTTPException


def delivery_mode() -> str:
    mode = os.getenv("OTP_DELIVERY", "smtp")
    if mode == "file":
        return "development_file" if os.getenv("APP_ENV") == "development" else "unconfigured"
    if mode == "smtp" and os.getenv("SMTP_HOST") and os.getenv("SMTP_FROM"):
        return "smtp"
    return "unconfigured"


def ensure_delivery() -> None:
    if delivery_mode() == "unconfigured":
        raise HTTPException(503, "OTP email delivery is not configured")


def send_otp(email: str, code: str, challenge_id: str, purpose: str, project_id: str) -> None:
    ensure_delivery()
    if delivery_mode() == "development_file":
        # Explicit opt-in only, not a fallback on SMTP errors. Treat this file as
        # a temporary mailbox with sensitive data; never mount it as static files.
        path = Path(".kestrel/otp-outbox.ndjson")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "a") as mailbox:
            os.fchmod(mailbox.fileno(), 0o600)
            mailbox.write(
                json.dumps(
                    {
                        "to": email,
                        "code": code,
                        "challenge_id": challenge_id,
                        "purpose": purpose,
                        "project_id": project_id,
                        "sent_at": datetime.now(timezone.utc).isoformat(),
                    }
                )
                + "\n"
            )
        return
    message = EmailMessage()
    message["Subject"] = "Your application verification code"
    message["From"] = os.environ["SMTP_FROM"]
    message["To"] = email
    message.set_content(
        f"Your {purpose.replace('_', ' ')} code is {code}. It expires in 10 minutes.\n"
        "If you did not request this code, ignore this message. Never share it with anyone."
    )
    try:
        context = ssl.create_default_context()
        host = os.environ["SMTP_HOST"]
        if os.getenv("SMTP_SSL", "false").lower() == "true":
            connection = smtplib.SMTP_SSL(host, int(os.getenv("SMTP_PORT", "465")), timeout=10, context=context)
        else:
            connection = smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=10)
        with connection as smtp:
            if os.getenv("SMTP_SSL", "false").lower() != "true":
                smtp.starttls(context=context)
            if os.getenv("SMTP_USERNAME"):
                smtp.login(os.environ["SMTP_USERNAME"], os.getenv("SMTP_PASSWORD", ""))
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException, ValueError):
        raise HTTPException(503, "OTP delivery failed; retry later") from None
