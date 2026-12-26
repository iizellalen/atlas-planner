"""WhatsApp via CallMeBot — free, personal, send-only.

One-time setup (docs/guide.md §4):
  1. Add the CallMeBot number to your contacts and send it
     "I allow callmebot to send me messages" on WhatsApp.
  2. It replies with your API key. Put it in .env:
        CALLMEBOT_PHONE=+33612345678
        CALLMEBOT_APIKEY=123456

CallMeBot is a free hobby service: keep the volume low (a few messages a day)
and don't count on it for anything critical — that's why the important alarms
also live in Apple Calendar.
"""

from __future__ import annotations

import requests

from planner import config
from planner.notify.base import Message, NotifyError

API_URL = "https://api.callmebot.com/whatsapp.php"


class CallMeBotWhatsApp:
    name = "whatsapp"

    def __init__(self, phone: str | None = None, apikey: str | None = None, timeout: float = 20.0):
        self.phone = phone if phone is not None else config.env("CALLMEBOT_PHONE")
        self.apikey = apikey if apikey is not None else config.env("CALLMEBOT_APIKEY")
        self.timeout = timeout

    def configured(self) -> bool:
        return bool(self.phone and self.apikey)

    def send(self, message: Message) -> None:
        if not self.configured():
            raise NotifyError("CALLMEBOT_PHONE / CALLMEBOT_APIKEY missing in .env")
        try:
            r = requests.get(
                API_URL,
                params={"phone": self.phone, "text": message.full_text(), "apikey": self.apikey},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise NotifyError(f"CallMeBot unreachable: {type(exc).__name__}") from None
        body = r.text.lower()
        # CallMeBot answers 200 with an HTML page; errors say so in the text.
        if r.status_code != 200 or "error" in body or "invalid" in body:
            raise NotifyError(f"CallMeBot refused (HTTP {r.status_code})")
