"""Phase 4 extras: small pure functions (no database), each unit-tested.

- grade_multiplier   weak / high-coefficient subjects get a little more time
- leisure_earned     started blocks earn guilt-free leisure minutes
- rotate             pick one item from a list, changing every day / block
- leave_by           "leave at 13:35" for an event with a known travel time
- common_free        free time you share with a classmate (study buddy)
- activity_in_block  did a commit / submission happen during (or right after) a block?
"""

from __future__ import annotations

from datetime import datetime, timedelta

from planner.engine.scheduler_greedy import subtract
from planner.engine.types import Busy, Window

WEAK_BOOST = 1.25
COEF_BOOST_CAP = 1.25


def grade_multiplier(average: float, coefficient: float, weak_below: float) -> float:
    """×1.25 if your average (/20) is below `weak_below`, and up to ×1.25 more for a high coefficient.

    coefficient 1 -> ×1.0, 3 -> ×1.1, 6+ -> ×1.25. Never below 1: grades only ever ADD time.
    """
    m = WEAK_BOOST if average < weak_below else 1.0
    return round(m * min(1.0 + 0.05 * max(coefficient - 1.0, 0.0), COEF_BOOST_CAP), 4)


def leisure_earned(started_minutes: list[int], pct: int) -> int:
    """Leisure minutes earned: `pct`% of the minutes of every block you started."""
    return int(sum(started_minutes) * pct / 100)


def rotate(items: list[str], n: int) -> str:
    """A different item each time n changes ('' when the list is empty)."""
    return items[n % len(items)] if items else ""


def travel_minutes(location: str, places: dict[str, int]) -> int | None:
    """Travel time of the first place keyword found in the event's location (case-insensitive)."""
    loc = location.lower()
    for key, minutes in places.items():
        if key.strip() and key.lower().strip() in loc:
            return int(minutes)
    return None


def leave_by(start: datetime, travel_min: int, margin_min: int = 5) -> datetime:
    """When to leave so you arrive `margin_min` early."""
    return start - timedelta(minutes=travel_min + margin_min)


def common_free(windows: list[Window], mine: list[Busy], theirs: list[Busy], min_minutes: int = 45) -> list[tuple[datetime, datetime]]:
    """Parts of `windows` where neither of you is busy, at least `min_minutes` long."""
    segs = [(w.start, w.end, w.energy) for w in windows]
    for b in mine + theirs:
        segs = subtract(segs, b.start, b.end)
    return [(a, z) for a, z, _ in sorted(segs) if (z - a) >= timedelta(minutes=min_minutes)]


def activity_in_block(start: datetime, end: datetime, times: list[datetime], after_min: int = 120) -> bool:
    """True if something happened between the block start and `after_min` after its end
    (you often push / submit a bit later than planned)."""
    hi = end + timedelta(minutes=after_min)
    return any(start <= t <= hi for t in times)


# ---------------------------------------------------------------- Phase 5: learned energy windows
def learned_level(started: int, total: int, min_n: int = 4) -> str | None:
    """Energy level your own start rate suggests for a window (None = not enough data yet).

    ≥ 75% of blocks started -> high · 45–75% -> medium · below -> low.
    """
    if total < min_n:
        return None
    rate = started / total
    return "high" if rate >= 0.75 else ("medium" if rate >= 0.45 else "low")
