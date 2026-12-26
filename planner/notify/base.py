"""The one notification interface every channel implements.

A *channel* is a way to reach your phone: WhatsApp (CallMeBot), ntfy, and in
later phases maybe others. They all look the same to the rest of the app:

    channel.configured() -> bool       # are its keys in .env?
    channel.send(message)              # raises NotifyError if it didn't work

The router (router.py) picks the channels, applies dry-run, and records every
message in the `outbox` table.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class NotifyError(Exception):
    """A channel couldn't deliver the message (network down, bad key, …)."""


@dataclass
class Message:
    kind: str  # 'morning' | 'catchup' | 'nudge' | 'debrief' | 'test'
    text: str
    link: str = ""  # page in the app where you tap the buttons
    dedupe_key: str = ""  # same key = never sent twice
    title: str = "Atlas"

    def full_text(self) -> str:
        """What actually goes out: the text, then the link on its own line."""
        return f"{self.text}\n{self.link}" if self.link else self.text


class Channel(Protocol):
    name: str

    def configured(self) -> bool: ...

    def send(self, message: Message) -> None: ...
