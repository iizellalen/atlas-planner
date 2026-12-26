"""Study buddy: evenings / weekend windows when both you and a classmate are free.

The classmate shares their ADE iCal link; put it in .env as BUDDY_ICS_URL
(it's a secret link, like yours). It's read-only and never stored in the database.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy.orm import Session

from planner import config
from planner.engine.extras import common_free
from planner.engine.types import Busy
from planner.ingest.ics_common import fetch, parse_ics
from planner.services import planning
from planner.timeutil import week_days


def buddy_busy(data: bytes, days: list[date]) -> list[Busy]:
    return [Busy(e.start, e.end, "class", e.title) for e in parse_ics(data, days[0], days[-1]) if not e.all_day]


def shared_slots(s: Session, ws: date, data: bytes | None = None) -> list[tuple[datetime, datetime]]:
    """Common free windows in week ws. `data` = the buddy's .ics (tests); default = download BUDDY_ICS_URL."""
    days = week_days(ws)
    if data is None:
        data, _ = fetch(config.env("BUDDY_ICS_URL"), config.CACHE_DIR / "buddy.ics")
    blocks = planning.week_blocks(s, ws, ("approved",))
    mine = planning.all_busy(s, days) + [Busy(b.start, b.end, "block", b.title) for b in blocks]
    return common_free(planning.energy_windows(s, days, ws), mine, buddy_busy(data, days))
