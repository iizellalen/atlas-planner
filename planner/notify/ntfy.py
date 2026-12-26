"""ntfy — free push notifications (optional backup channel).

Install the ntfy app on your iPhone and subscribe to a topic. The topic name works
like a password (anyone who knows it can read it), so pick a long random one and
keep it in .env only:
    NTFY_TOPIC=plannner-7c1f9e2a4b...
    NTFY_SERVER=https://ntfy.sh        (default)

Tapping the notification opens the link (the matching page in the app).
"""

from __future__ import annotations

import requests

from planner import config
from planner.notify.base import Message, NotifyError


class Ntfy:
    name = "ntfy"

    def __init__(self, topic: str | None = None, server: str | None = None, timeout: float = 15.0):
        self.topic = topic if topic is not None else config.env("NTFY_TOPIC")
        self.server = (server if server is not None else config.env("NTFY_SERVER", "https://ntfy.sh")).rstrip("/")
        self.timeout = timeout

    def configured(self) -> bool:
        return bool(self.topic)

    def send(self, message: Message) -> None:
        if not self.configured():
            raise NotifyError("NTFY_TOPIC missing in .env")
        headers = {"Title": message.title}
        if message.link:
            headers["Click"] = message.link  # tap -> opens the page
        try:
            r = requests.post(
                f"{self.server}/{self.topic}", data=message.text.encode("utf-8"), headers=headers, timeout=self.timeout
            )
        except requests.RequestException as exc:
            raise NotifyError(f"ntfy unreachable: {type(exc).__name__}") from None
        if r.status_code >= 300:
            raise NotifyError(f"ntfy refused (HTTP {r.status_code})")
