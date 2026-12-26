"""Export approved blocks to an .ics file with alarms.

Import it into Apple Calendar (double-click the file, choose a calendar named
"Atlas"). The UID of each block is stable, so re-importing an updated week
updates events instead of duplicating them in most calendar apps; if you ever
see duplicates, delete the "Atlas" calendar and import again.

The alarm shows ONLY the first tiny step (the point is to make starting easy).

Deadlines are exported too, as short "Due: …" events with two alarms (18:00 the
evening before, 08:00 on the day). These alarms live in Apple Calendar, so they
ring on your iPhone even when the Mac is off or asleep.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import icalendar

from planner.timeutil import UTC, now


@dataclass
class ExportBlock:
    block_id: int
    title: str
    start: datetime
    end: datetime
    tiny_step: str = ""
    notes: str = ""  # extra description lines (if-then plan, low-energy version…)


@dataclass
class ExportDeadline:
    task_id: int
    title: str
    due: datetime  # aware
    alarms_at: list[datetime]  # absolute alarm times (aware)


def block_uid(block_id: int) -> str:
    return f"plannner-block-{block_id}@plannner.local"


def deadline_uid(task_id: int) -> str:
    return f"plannner-deadline-{task_id}@plannner.local"


def blocks_to_ics(
    blocks: list[ExportBlock],
    alarm_minutes_before: int = 10,
    calendar_name: str = "Atlas",
    stamp: datetime | None = None,
    deadlines: list[ExportDeadline] | None = None,
) -> bytes:
    cal = icalendar.Calendar()
    cal.add("prodid", "-//Atlas//Week planner//EN")
    cal.add("version", "2.0")
    cal.add("calscale", "GREGORIAN")
    cal.add("x-wr-calname", calendar_name)
    stamp = (stamp or now()).astimezone(UTC)

    for b in blocks:
        ev = icalendar.Event()
        ev.add("uid", block_uid(b.block_id))
        ev.add("dtstamp", stamp)
        ev.add("dtstart", b.start.astimezone(UTC))
        ev.add("dtend", b.end.astimezone(UTC))
        ev.add("summary", b.title)
        desc = []
        if b.tiny_step:
            desc.append(f"First tiny step: {b.tiny_step}")
        if b.notes:
            desc.append(b.notes)
        if desc:
            ev.add("description", "\n\n".join(desc))
        if alarm_minutes_before >= 0:
            alarm = icalendar.Alarm()
            alarm.add("action", "DISPLAY")
            alarm.add("description", b.tiny_step or b.title)
            alarm.add("trigger", timedelta(minutes=-alarm_minutes_before))
            ev.add_component(alarm)
        cal.add_component(ev)

    for d in deadlines or []:
        ev = icalendar.Event()
        ev.add("uid", deadline_uid(d.task_id))
        ev.add("dtstamp", stamp)
        ev.add("dtstart", (d.due - timedelta(minutes=15)).astimezone(UTC))
        ev.add("dtend", d.due.astimezone(UTC))
        ev.add("summary", f"⏰ Due: {d.title}")
        for at in d.alarms_at:
            alarm = icalendar.Alarm()
            alarm.add("action", "DISPLAY")
            alarm.add("description", f"Due: {d.title}")
            # An absolute trigger (a date-time, not "N minutes before").
            alarm.add("trigger", at.astimezone(UTC))
            ev.add_component(alarm)
        cal.add_component(ev)
    return cal.to_ical()
