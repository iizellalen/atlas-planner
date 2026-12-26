"""Apple Reminders + Calendar through EventKit (macOS only, via pyobjc).

One-time setup, in Terminal (macOS asks you to allow access, twice):

    .venv/bin/pip install -r requirements-mac.txt
    .venv/bin/python -m planner.apple.eventkit allow
    .venv/bin/python -m planner.apple.eventkit lists      # check: shows your lists/calendars

Then Settings → Apple in the app. Everything iCloud syncs to your iPhone by itself.

Safety, in code (see planner/sync/runner.py for the rules):
- this class never deletes anything (there is no delete method at all);
- "archive" = move to the archive list/calendar (+ tick the reminder);
- only items listed in the apple_link table (created by the app) are ever changed.

The background job (launchd) runs as its own process: if macOS never asked it for
access, run `allow` once from Terminal with the same python, or allow
"python3.11" in System Preferences → Security & Privacy → Privacy → Reminders / Calendars.
"""

from __future__ import annotations

import sys
import threading
from datetime import datetime, timedelta, timezone

import EventKit  # pyobjc-framework-EventKit
import Foundation

from planner import config
from planner.sync.base import EVENT, REMINDER, ExternalItem, ItemSpec, StoreError
from planner.timeutil import to_local

AUTHORIZED = 3  # EKAuthorizationStatusAuthorized (= FullAccess on macOS 14+)
_TYPES = {REMINDER: EventKit.EKEntityTypeReminder, EVENT: EventKit.EKEntityTypeEvent}


def _ns(dt: datetime) -> Foundation.NSDate:
    return Foundation.NSDate.dateWithTimeIntervalSince1970_(dt.timestamp())


def _py(nsdate) -> datetime | None:
    if nsdate is None:
        return None
    return datetime.fromtimestamp(nsdate.timeIntervalSince1970(), tz=timezone.utc)


def _components(dt: datetime) -> Foundation.NSDateComponents:
    """A reminder's due date is a set of 'components' (year, month, …) in a time zone."""
    loc = to_local(dt)
    c = Foundation.NSDateComponents.alloc().init()
    c.setYear_(loc.year)
    c.setMonth_(loc.month)
    c.setDay_(loc.day)
    c.setHour_(loc.hour)
    c.setMinute_(loc.minute)
    c.setTimeZone_(Foundation.NSTimeZone.timeZoneWithName_(config.TZ_NAME))
    return c


def _from_components(comps) -> datetime | None:
    if comps is None:
        return None
    cal = Foundation.NSCalendar.currentCalendar()
    return _py(cal.dateFromComponents_(comps))


def _wait(start_call) -> object:
    """EventKit answers some calls later (a 'completion handler'): wait for it, max 20 s."""
    done, box = threading.Event(), {}

    def handler(*args):
        box["args"] = args
        done.set()

    start_call(handler)
    loop = Foundation.NSRunLoop.currentRunLoop()
    for _ in range(200):
        if done.is_set():
            break
        loop.runUntilDate_(Foundation.NSDate.dateWithTimeIntervalSinceNow_(0.1))
    if not done.is_set():
        raise StoreError("EventKit didn't answer (timeout)")
    return box["args"]


def auth_status() -> dict[str, int]:
    return {k: int(EventKit.EKEventStore.authorizationStatusForEntityType_(t)) for k, t in _TYPES.items()}


class EventKitStore:
    name = "Apple (EventKit)"

    def __init__(self) -> None:
        self._store = None  # created only once access is granted (avoids log noise)

    @property
    def store(self):
        if self._store is None:
            self._store = EventKit.EKEventStore.alloc().init()
        return self._store

    # --- status / lists --------------------------------------------------------
    def status(self) -> tuple[bool, str]:
        st = auth_status()
        allowed = [k for k, v in st.items() if v == AUTHORIZED]
        if not allowed:
            return False, ("no access to Reminders/Calendar yet — run "
                           "`.venv/bin/python -m planner.apple.eventkit allow` in Terminal once")
        missing = [k for k in st if k not in allowed]
        return True, "access OK" + (f" (no access to {', '.join(missing)}s)" if missing else "")

    def _check(self, kind: str) -> None:
        if auth_status()[kind] != AUTHORIZED:
            raise StoreError(f"no access to Apple {kind}s (run `python -m planner.apple.eventkit allow`)")

    def _calendars(self, kind: str) -> list:
        self._check(kind)
        return list(self.store.calendarsForEntityType_(_TYPES[kind]) or [])

    def _calendar(self, kind: str, name: str):
        for c in self._calendars(kind):
            if c.title() == name:
                return c
        raise StoreError(f"{kind} list {name!r} not found")

    def lists(self, kind: str) -> list[str]:
        try:
            return sorted({str(c.title()) for c in self._calendars(kind)})
        except StoreError:
            return []

    def ensure_list(self, kind: str, name: str) -> None:
        if name in self.lists(kind):
            return
        cal = EventKit.EKCalendar.calendarForEntityType_eventStore_(_TYPES[kind], self.store)
        cal.setTitle_(name)
        default = (self.store.defaultCalendarForNewReminders() if kind == REMINDER
                   else self.store.defaultCalendarForNewEvents())
        if default is None:
            raise StoreError("no default account for new lists (is iCloud set up?)")
        cal.setSource_(default.source())  # same account (iCloud) -> syncs to the iPhone
        ok, err = self.store.saveCalendar_commit_error_(cal, True, None)
        if not ok:
            raise StoreError(f"couldn't create {name!r}: {err}")

    # --- reading ----------------------------------------------------------------
    @staticmethod
    def _alarms(it, anchor: datetime | None) -> list[datetime]:
        out = []
        for a in list(it.alarms() or []):
            if a.absoluteDate() is not None:
                out.append(_py(a.absoluteDate()))
            elif anchor is not None:
                out.append(anchor + timedelta(seconds=float(a.relativeOffset())))
        return out

    def _to_item(self, it) -> ExternalItem:
        if it.isKindOfClass_(EventKit.EKReminder):
            due = _from_components(it.dueDateComponents())
            return ExternalItem(
                id=str(it.calendarItemIdentifier()), kind=REMINDER, title=str(it.title() or ""),
                list_name=str(it.calendar().title()), due=due,
                notes=str(it.notes() or ""), completed=bool(it.isCompleted()), completed_at=_py(it.completionDate()),
                priority=int(it.priority()), alarms=self._alarms(it, due),
            )
        return ExternalItem(
            id=str(it.calendarItemIdentifier()), kind=EVENT, title=str(it.title() or ""),
            list_name=str(it.calendar().title()), start=_py(it.startDate()), end=_py(it.endDate()),
            notes=str(it.notes() or ""), all_day=bool(it.isAllDay()), alarms=self._alarms(it, _py(it.startDate())),
        )

    def fetch(self, kind, list_names=None, start=None, end=None, include_completed=False):
        cals = [c for c in self._calendars(kind) if list_names is None or c.title() in list_names]
        if not cals:
            return []
        if kind == EVENT:
            if start is None or end is None:
                raise StoreError("events need a start and end date")
            pred = self.store.predicateForEventsWithStartDate_endDate_calendars_(_ns(start), _ns(end), cals)
            return [self._to_item(e) for e in (self.store.eventsMatchingPredicate_(pred) or [])]
        pred = (self.store.predicateForRemindersInCalendars_(cals) if include_completed
                else self.store.predicateForIncompleteRemindersWithDueDateStarting_ending_calendars_(None, None, cals))
        (reminders,) = _wait(lambda h: self.store.fetchRemindersMatchingPredicate_completion_(pred, h))
        return [self._to_item(r) for r in (reminders or [])]

    def _raw(self, item_id: str):
        it = self.store.calendarItemWithIdentifier_(item_id)
        if it is None:
            raise StoreError("item not found (deleted on the phone?)")
        return it

    def get(self, item_id):
        try:
            return self._to_item(self._raw(item_id))
        except StoreError:
            return None

    # --- writing (no delete, ever) ------------------------------------------------
    def _fill(self, it, spec: ItemSpec, is_reminder: bool) -> None:
        it.setTitle_(spec.title)
        it.setNotes_(spec.notes or None)
        if is_reminder:
            it.setDueDateComponents_(_components(spec.due) if spec.due else None)
        else:
            it.setStartDate_(_ns(spec.start))
            it.setEndDate_(_ns(spec.end))
        for old in list(it.alarms() or []):
            it.removeAlarm_(old)
        for a in spec.alarms:
            it.addAlarm_(EventKit.EKAlarm.alarmWithAbsoluteDate_(_ns(a)))

    def _save(self, it) -> None:
        if it.isKindOfClass_(EventKit.EKReminder):
            ok, err = self.store.saveReminder_commit_error_(it, True, None)
        else:
            ok, err = self.store.saveEvent_span_commit_error_(it, EventKit.EKSpanThisEvent, True, None)
        if not ok:
            raise StoreError(f"save failed: {err}")

    def create(self, kind, list_name, spec: ItemSpec) -> str:
        cal = self._calendar(kind, list_name)
        it = (EventKit.EKReminder.reminderWithEventStore_(self.store) if kind == REMINDER
              else EventKit.EKEvent.eventWithEventStore_(self.store))
        it.setCalendar_(cal)
        self._fill(it, spec, kind == REMINDER)
        self._save(it)
        return str(it.calendarItemIdentifier())

    def update(self, item_id, spec: ItemSpec) -> None:
        it = self._raw(item_id)
        self._fill(it, spec, bool(it.isKindOfClass_(EventKit.EKReminder)))
        self._save(it)

    def move(self, item_id, list_name, completed=None) -> None:
        it = self._raw(item_id)
        is_reminder = bool(it.isKindOfClass_(EventKit.EKReminder))
        it.setCalendar_(self._calendar(REMINDER if is_reminder else EVENT, list_name))
        if completed is not None and is_reminder:
            it.setCompleted_(bool(completed))
        self._save(it)


# ---------------------------------------------------------------- command line
def request_access() -> dict[str, bool]:
    """Ask macOS for access (shows the system prompts the first time)."""
    store = EventKit.EKEventStore.alloc().init()
    out = {}
    for kind, t in _TYPES.items():
        if kind == REMINDER and hasattr(store, "requestFullAccessToRemindersWithCompletion_"):  # macOS 14+
            granted, _ = _wait(lambda h: store.requestFullAccessToRemindersWithCompletion_(h))
        elif kind == EVENT and hasattr(store, "requestFullAccessToEventsWithCompletion_"):
            granted, _ = _wait(lambda h: store.requestFullAccessToEventsWithCompletion_(h))
        else:
            granted, _ = _wait(lambda h, t=t: store.requestAccessToEntityType_completion_(t, h))
        out[kind] = bool(granted)
    return out


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "status"
    if cmd == "allow":
        for kind, ok in request_access().items():
            print(f"{'✅' if ok else '❌'} {kind}s")
        print("If you see ❌: System Preferences → Security & Privacy → Privacy → Reminders / Calendars.")
    elif cmd == "lists":
        st = EventKitStore()
        print("Reminders lists:", ", ".join(st.lists(REMINDER)) or "—")
        print("Calendars:", ", ".join(st.lists(EVENT)) or "—")
    else:
        labels = {0: "not asked yet", 1: "restricted", 2: "denied", 3: "allowed", 4: "write-only"}
        for kind, v in auth_status().items():
            print(f"{kind}s: {labels.get(v, v)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
