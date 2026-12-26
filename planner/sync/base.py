"""The interface between the app and a reminders/calendar store (Apple via EventKit,
or the in-memory fake used by tests and demo mode).

Rules every store follows (your spec):
- NEVER delete anything. "Archive" = a reminder is completed and moved to the
  archive list; an event is moved to the archive calendar.
- The app only ever changes items it created itself (tracked in AppleLink).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

REMINDER, EVENT = "reminder", "event"


@dataclass
class ItemSpec:
    """What we want an item to look like."""

    title: str
    start: datetime | None = None  # events
    end: datetime | None = None  # events
    due: datetime | None = None  # reminders
    notes: str = ""
    alarms: list[datetime] = field(default_factory=list)  # absolute alarm times


@dataclass
class ExternalItem:
    """An item as read from the store."""

    id: str
    kind: str  # 'reminder' | 'event'
    title: str
    list_name: str
    start: datetime | None = None
    end: datetime | None = None
    due: datetime | None = None
    notes: str = ""
    completed: bool = False
    completed_at: datetime | None = None
    priority: int = 0  # Apple: 0 none, 1 high … 5 medium … 9 low
    all_day: bool = False
    alarms: list[datetime] = field(default_factory=list)  # absolute alarm times


class StoreError(Exception):
    """The store refused (no permission, not on a Mac, …)."""


class Store(Protocol):
    name: str

    def status(self) -> tuple[bool, str]:
        """(usable?, human message)"""

    def lists(self, kind: str) -> list[str]:
        """Names of the reminder lists / calendars."""

    def ensure_list(self, kind: str, name: str) -> None: ...

    def fetch(self, kind: str, list_names: list[str] | None, start: datetime | None = None,
              end: datetime | None = None, include_completed: bool = False) -> list[ExternalItem]: ...

    def get(self, item_id: str) -> ExternalItem | None: ...

    def create(self, kind: str, list_name: str, spec: ItemSpec) -> str: ...

    def update(self, item_id: str, spec: ItemSpec) -> None: ...

    def move(self, item_id: str, list_name: str, completed: bool | None = None) -> None:
        """Move to another list/calendar (archive / un-archive); completed=True/False sets a reminder's tick."""
