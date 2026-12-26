"""Extra study windows on campus + evening wind-down + sleep-backward bedtime.

- Gap finder: a free gap between two classes (≥ 90 min by default, lunch excluded)
  becomes an "on campus" window -> the planner may put a block there.
- Library: on an early-finish day (last class ends ≤ 16:00), one hour right after
  the last class is offered ("stay 1 more hour at the library").
- After the gym: a study window right after a gym session (before going home).
- Wind-down: no study in the 30 min before bedtime.
- Sleep backward: bedtime = tomorrow's first class − commute − morning routine − sleep,
  if that's earlier than your usual bedtime.

All windows here have energy "campus" (ranked like "medium").
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from planner.engine.types import Busy, PlacedBlock, Window
from planner.timeutil import add_minutes, local_date, local_dt, minutes_between, to_local

CAMPUS = "campus"
MIN_CAMPUS_WINDOW = 45  # minutes


def _classes_by_day(busy: list[Busy]) -> dict[date, list[Busy]]:
    out: dict[date, list[Busy]] = {}
    for b in busy:
        if b.kind in ("class", "exam"):
            out.setdefault(local_date(b.start), []).append(b)
    for v in out.values():
        v.sort(key=lambda b: b.start)
    return out


def gap_windows(
    busy: list[Busy],
    min_gap_min: int = 90,
    buffer_min: int = 10,
    lunch: tuple[time, time] | None = (time(12, 0), time(13, 15)),
) -> list[Window]:
    """Free gaps between two classes of the same day (lunch removed)."""
    out = []
    for d, classes in _classes_by_day(busy).items():
        for a, b in zip(classes, classes[1:]):
            if minutes_between(a.end, b.start) < min_gap_min:
                continue
            start, end = add_minutes(a.end, buffer_min), add_minutes(b.start, -buffer_min)
            parts = [(start, end)]
            if lunch:
                ls, le = local_dt(d, lunch[0]), local_dt(d, lunch[1])
                parts = [(s, min(e, ls)) for s, e in parts if s < ls] + [(max(s, le), e) for s, e in parts if e > le]
            for s, e in parts:
                if minutes_between(s, e) >= MIN_CAMPUS_WINDOW:  # shorter isn't worth unpacking your bag
                    out.append(Window(s, e, CAMPUS))
    return out


def library_windows(busy: list[Busy], early_until: time = time(16, 0), minutes: int = 60, buffer_min: int = 10) -> list[Window]:
    """Early-finish days: one hour on campus right after the last class."""
    out = []
    for classes in _classes_by_day(busy).values():
        last = max(classes, key=lambda b: b.end)
        if to_local(last.end).time() <= early_until:
            start = add_minutes(last.end, buffer_min)
            out.append(Window(start, add_minutes(start, minutes), CAMPUS))
    return out


def after_gym_windows(gym_blocks: list[PlacedBlock], minutes: int = 60, buffer_min: int = 10) -> list[Window]:
    """A study window right after each gym session."""
    out = []
    for g in gym_blocks:
        start = add_minutes(g.end, buffer_min)
        out.append(Window(start, add_minutes(start, minutes), CAMPUS))
    return out


def stay_until(windows: list[Window]) -> dict[date, datetime]:
    """Latest end of campus windows per day: you go home after that, so the
    'getting home' buffer starts then (not right after the last class)."""
    out: dict[date, datetime] = {}
    for w in windows:
        d = local_date(w.start)
        if d not in out or w.end > out[d]:
            out[d] = w.end
    return out


def wind_down(bedtimes: dict[date, datetime], minutes: int = 30) -> list[Busy]:
    """No study in the last `minutes` before bedtime."""
    return [Busy(add_minutes(bt, -minutes), bt, "routine", "Wind-down") for bt in bedtimes.values() if minutes > 0]


def sleep_backward_bedtime(
    usual: datetime,
    next_first_class: datetime | None,
    commute_min: int = 30,
    morning_min: int = 45,
    sleep_hours: float = 8.0,
    earliest: time = time(21, 30),
) -> datetime:
    """Bedtime for tonight, counted backwards from tomorrow's first class.

    Example: class 08:00, commute 30, morning 45, sleep 8 h -> 22:45 (if earlier than usual).
    Never earlier than `earliest` (21:30) — that would be unrealistic.
    """
    if next_first_class is None:
        return usual
    wake = add_minutes(next_first_class, -(commute_min + morning_min))
    bt = wake - timedelta(hours=sleep_hours)
    floor = local_dt(local_date(usual), earliest)
    return max(min(usual, bt), floor)
