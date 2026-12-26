"""An in-memory store that behaves like Apple Reminders/Calendar.

Used by the tests and by demo mode, so you can try the whole Apple flow
(preview, sync, tick a reminder, undo) without touching your real data.
"""

from __future__ import annotations

import itertools
from dataclasses import replace
from datetime import datetime

from planner.sync.base import EVENT, REMINDER, ExternalItem, ItemSpec, StoreError


class FakeStore:
    name = "demo (fake Apple)"

    def __init__(self) -> None:
        self.items: dict[str, ExternalItem] = {}
        self.alarms: dict[str, list[datetime]] = {}
        self._lists: dict[str, set[str]] = {REMINDER: {"Reminders"}, EVENT: {"Home", "Work"}}
        self._ids = itertools.count(1)
        self.writes: list[tuple[str, str]] = []  # (action, id) — lets tests check nothing was written

    # --- helpers for demo / tests ------------------------------------------------
    def add_foreign(self, item: ExternalItem) -> ExternalItem:
        """An item YOU made on your phone (not created by the app)."""
        self._lists.setdefault(item.kind, set()).add(item.list_name)
        self.items[item.id] = item
        return item

    def tick(self, item_id: str, when: datetime) -> None:
        """Simulate ticking a reminder on the iPhone."""
        it = self.items[item_id]
        self.items[item_id] = replace(it, completed=True, completed_at=when)

    # --- Store interface ----------------------------------------------------------
    def status(self) -> tuple[bool, str]:
        return True, "Demo store (nothing leaves the app)"

    def lists(self, kind: str) -> list[str]:
        return sorted(self._lists.get(kind, set()))

    def ensure_list(self, kind: str, name: str) -> None:
        self._lists.setdefault(kind, set()).add(name)

    def fetch(self, kind, list_names=None, start=None, end=None, include_completed=False):
        out = []
        for it in self.items.values():
            if it.kind != kind or (list_names is not None and it.list_name not in list_names):
                continue
            if it.completed and not include_completed:
                continue
            t0 = it.start or it.due
            if start and end and t0 and not (start <= t0 < end):
                continue
            out.append(it)
        return out

    def get(self, item_id):
        it = self.items.get(item_id)
        return replace(it, alarms=list(self.alarms.get(item_id, []))) if it else None

    def create(self, kind, list_name, spec: ItemSpec) -> str:
        if list_name not in self._lists.get(kind, set()):
            raise StoreError(f"list {list_name!r} doesn't exist")
        item_id = f"fake-{next(self._ids)}"
        self.items[item_id] = ExternalItem(item_id, kind, spec.title, list_name, spec.start, spec.end, spec.due, spec.notes)
        self.alarms[item_id] = list(spec.alarms)
        self.writes.append(("create", item_id))
        return item_id

    def _get_or_fail(self, item_id: str) -> ExternalItem:
        if item_id not in self.items:
            raise StoreError("item not found")
        return self.items[item_id]

    def update(self, item_id, spec: ItemSpec) -> None:
        it = self._get_or_fail(item_id)
        self.items[item_id] = replace(it, title=spec.title, start=spec.start, end=spec.end, due=spec.due, notes=spec.notes)
        self.alarms[item_id] = list(spec.alarms)
        self.writes.append(("update", item_id))

    def move(self, item_id, list_name, completed=None) -> None:
        it = self._get_or_fail(item_id)
        self._lists.setdefault(it.kind, set()).add(list_name)
        self.items[item_id] = replace(it, list_name=list_name, completed=it.completed if completed is None else completed)
        self.writes.append(("move", item_id))
