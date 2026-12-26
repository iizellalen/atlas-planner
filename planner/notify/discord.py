"""Discord webhook (free): used only for the optional weekly accountability message to a friend / server.

Setup: Discord channel → Edit → Integrations → Webhooks → New → copy URL into .env:
    DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...
"""

from __future__ import annotations

import requests

from planner import config
from planner.notify.base import Message, NotifyError


class DiscordWebhook:
    name = "discord"

    def __init__(self, url: str | None = None, timeout: float = 15.0):
        self.url = url if url is not None else config.env("DISCORD_WEBHOOK_URL")
        self.timeout = timeout

    def configured(self) -> bool:
        return bool(self.url)

    def send(self, message: Message) -> None:
        if not self.configured():
            raise NotifyError("DISCORD_WEBHOOK_URL missing in .env")
        try:
            r = requests.post(self.url, json={"content": message.full_text()[:1900]}, timeout=self.timeout)
        except requests.RequestException as exc:
            raise NotifyError(f"Discord unreachable: {type(exc).__name__}") from None
        if r.status_code >= 300:
            raise NotifyError(f"Discord refused (HTTP {r.status_code})")
