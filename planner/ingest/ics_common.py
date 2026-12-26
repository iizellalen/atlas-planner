"""Parse any .ics feed into simple event dicts (shared by ADE and personal calendars).

- Recurring events (RRULE) are expanded with `recurring-ical-events`.
- Times with TZID, UTC 'Z' times and floating times are all converted to aware UTC
  (floating = no timezone -> interpreted as Paris time).
- All-day events are kept but flagged (they don't block time).
- Fetching uses a local cache so a temporary ADE outage doesn't empty your week.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path

import icalendar
import recurring_ical_events
import requests

from planner.config import TZ
from planner.timeutil import UTC


@dataclass
class RawEvent:
    uid: str
    title: str
    start: datetime  # aware UTC
    end: datetime  # aware UTC
    location: str
    description: str
    all_day: bool

    @property
    def raw_hash(self) -> str:
        """Fingerprint of everything that matters -> used to detect changes."""
        s = "|".join([self.title, self.start.isoformat(), self.end.isoformat(), self.location, self.description])
        return hashlib.sha256(s.encode()).hexdigest()[:32]


class FetchError(Exception):
    pass


def _to_utc(value: date | datetime) -> tuple[datetime, bool]:
    """Return (aware UTC datetime, is_all_day)."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=TZ)  # floating time = Paris
        return value.astimezone(UTC), False
    return datetime.combine(value, time(0, 0), tzinfo=TZ).astimezone(UTC), True


def parse_ics(data: bytes, window_start: date, window_end: date) -> list[RawEvent]:
    """All events (recurrences expanded) between window_start and window_end."""
    try:
        cal = icalendar.Calendar.from_ical(data)
    except Exception as exc:  # icalendar raises ValueError and friends on garbage
        raise FetchError(f"Not a valid .ics file ({exc})") from exc

    # UIDs that really repeat (RRULE/RDATE, or several VEVENTs = overridden occurrences).
    # (The expander adds RECURRENCE-ID to every result, so we can't rely on that.)
    uid_count: dict[str, int] = {}
    repeating: set[str] = set()
    for comp in cal.walk("VEVENT"):
        uid = str(comp.get("UID", ""))
        uid_count[uid] = uid_count.get(uid, 0) + 1
        if comp.get("RRULE") is not None or comp.get("RDATE") is not None:
            repeating.add(uid)
    repeating |= {u for u, n in uid_count.items() if n > 1}

    out: list[RawEvent] = []
    for comp in recurring_ical_events.of(cal).between(window_start, window_end):
        if comp.name != "VEVENT":
            continue
        if str(comp.get("STATUS", "")).upper() == "CANCELLED":
            continue
        dtstart = comp.decoded("DTSTART")
        start, all_day = _to_utc(dtstart)
        if comp.get("DTEND") is not None:
            end, _ = _to_utc(comp.decoded("DTEND"))
        elif comp.get("DURATION") is not None:
            end = start + comp.decoded("DURATION")
        else:
            end = start
        uid = str(comp.get("UID", ""))
        if uid in repeating:
            # one row per occurrence, keyed by its ORIGINAL start (RECURRENCE-ID), so a
            # moved occurrence shows up as "changed", not "cancelled + new"
            key = start
            if comp.get("RECURRENCE-ID") is not None:
                key, _ = _to_utc(comp.decoded("RECURRENCE-ID"))
            uid = f"{uid}@{key.isoformat()}"
        uid = uid or f"nouid-{start.isoformat()}"
        out.append(
            RawEvent(
                uid=uid,
                title=" ".join(str(comp.get("SUMMARY", "(no title)")).split()),
                start=start,
                end=end,
                location=" ".join(str(comp.get("LOCATION", "")).split()),
                description=str(comp.get("DESCRIPTION", "")).strip(),
                all_day=all_day,
            )
        )
    return out


def fetch(url: str, cache_file: Path, timeout: int = 20) -> tuple[bytes, str]:
    """Download an .ics URL. On failure, fall back to the last cached copy.

    Returns (data, note). Raises FetchError if there's neither a download nor a cache.
    """
    try:
        r = requests.get(url, timeout=timeout, headers={"User-Agent": "plannner/0.1"})
        r.raise_for_status()
        if b"BEGIN:VCALENDAR" not in r.content[:2000]:
            raise FetchError("the URL did not return a calendar (check the link)")
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_bytes(r.content)
        return r.content, "downloaded"
    except (requests.RequestException, FetchError) as exc:
        if cache_file.exists():
            return cache_file.read_bytes(), f"offline — using cached copy ({type(exc).__name__})"
        # Never str(exc) of a requests error: it contains the whole secret URL, and this message is stored and shown.
        status = getattr(getattr(exc, "response", None), "status_code", None)
        why = str(exc) if isinstance(exc, FetchError) else f"HTTP {status}" if status else type(exc).__name__
        raise FetchError(f"could not download and no cached copy: {why}") from None
