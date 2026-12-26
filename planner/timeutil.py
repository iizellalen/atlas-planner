"""Time helpers. Read this once — it explains how time works in the whole app.

Rules used everywhere:
1. Every datetime is timezone-AWARE (never "naive").
2. The database stores UTC. The UI shows Europe/Paris.
3. Arithmetic (adding minutes, durations) is done in UTC, because Python does
   "wall clock" arithmetic when both datetimes share the same ZoneInfo, which
   is wrong across DST changes (last Sunday of March / October).
4. "Wall clock" things (a window 19:30–22:30, a bedtime) are built with
   `local_dt(date, time)` and then converted to UTC.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from planner.config import TZ

UTC = timezone.utc
WEEKDAYS_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WEEKDAYS_FULL = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def now() -> datetime:
    """Current time, aware, in UTC."""
    return datetime.now(UTC)


def today() -> date:
    """Today's date in Paris."""
    return datetime.now(TZ).date()


def to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError(f"naive datetime not allowed: {dt!r}")
    return dt.astimezone(UTC)


def to_local(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError(f"naive datetime not allowed: {dt!r}")
    return dt.astimezone(TZ)


def local_date(dt: datetime) -> date:
    """The Paris calendar date of an instant."""
    return to_local(dt).date()


def local_dt(d: date, t: time) -> datetime:
    """Paris wall-clock time on a given day, returned in UTC."""
    return datetime.combine(d, t, tzinfo=TZ).astimezone(UTC)


def day_start(d: date) -> datetime:
    """Midnight (Paris) at the start of day d, in UTC."""
    return local_dt(d, time(0, 0))


def day_end(d: date) -> datetime:
    """Midnight (Paris) at the END of day d (= start of the next day), in UTC."""
    return local_dt(d + timedelta(days=1), time(0, 0))


def add_minutes(dt: datetime, minutes: float) -> datetime:
    """DST-safe: add minutes in UTC."""
    return to_utc(dt) + timedelta(minutes=minutes)


def minutes_between(a: datetime, b: datetime) -> int:
    """Whole minutes from a to b (DST-safe)."""
    return int((to_utc(b) - to_utc(a)).total_seconds() // 60)


def parse_hhmm(s: str) -> time:
    """'19:30' -> time(19, 30). '24:00' is accepted as 23:59."""
    hh, mm = s.strip().split(":")
    h, m = int(hh), int(mm)
    if h == 24:
        return time(23, 59)
    return time(h, m)


def fmt_hhmm(t: time | datetime) -> str:
    if isinstance(t, datetime):
        t = to_local(t)
    return f"{t.hour:02d}:{t.minute:02d}"


def week_start(d: date) -> date:
    """Monday of the week containing d."""
    return d - timedelta(days=d.weekday())


def week_days(monday: date) -> list[date]:
    return [monday + timedelta(days=i) for i in range(7)]


def round_up(dt: datetime, step_min: int = 5) -> datetime:
    """Round an instant up to the next multiple of `step_min` minutes."""
    dt = to_utc(dt)
    discard = timedelta(minutes=dt.minute % step_min, seconds=dt.second, microseconds=dt.microsecond)
    if discard == timedelta(0):
        return dt
    return dt - discard + timedelta(minutes=step_min)


def fmt_day(d: date) -> str:
    return f"{WEEKDAYS_EN[d.weekday()]} {d.day:02d}/{d.month:02d}"


def fmt_dt(dt: datetime) -> str:
    """'Thu 03/12 20:00' in Paris time."""
    loc = to_local(dt)
    return f"{fmt_day(loc.date())} {fmt_hhmm(loc)}"


def fmt_minutes(m: float) -> str:
    """135 -> '2h15', 45 -> '45 min'."""
    m = int(round(m))
    if m < 60:
        return f"{m} min"
    h, r = divmod(m, 60)
    return f"{h}h{r:02d}" if r else f"{h}h"
