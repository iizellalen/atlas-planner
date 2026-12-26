"""Email to YOURSELF (backup channel + daily digest / weekly summary). Optional.

Uses the app password of the account EMAIL_SEND_FROM. It can only ever send to that
account's own address — the app never emails anybody else and never replies to anything.
Turn on: add "email" to NOTIFY_CHANNELS (fallback channel) and/or EMAIL_DIGEST=true.
"""

from __future__ import annotations

import smtplib
from email.message import EmailMessage

from planner import config
from planner.notify.base import Message, NotifyError


class EmailToSelf:
    name = "email"

    def __init__(self, settings: dict | None = None):
        self.c = settings or config.smtp_settings()

    def configured(self) -> bool:
        return bool(self.c.get("user") and self.c.get("password"))

    def send(self, message: Message) -> None:
        if not self.configured():
            raise NotifyError("no email account in .env (EMAIL_1_USER / EMAIL_1_PASSWORD)")
        msg = EmailMessage()
        msg["From"] = msg["To"] = self.c["user"]  # to yourself only
        msg["Subject"] = f"[Atlas] {message.text.splitlines()[0][:80]}"
        msg.set_content(message.full_text())
        try:
            with smtplib.SMTP_SSL(self.c["host"], int(self.c["port"]), timeout=20) as smtp:
                smtp.login(self.c["user"], self.c["password"])
                smtp.send_message(msg)
        except (smtplib.SMTPException, OSError) as exc:
            raise NotifyError(f"SMTP: {type(exc).__name__}") from None
