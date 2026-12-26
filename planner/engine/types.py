"""Data shapes shared by the planning engine. All datetimes are aware (any tz)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time

from planner.timeutil import minutes_between, to_local

ENERGY_RANK = {"high": 0, "medium": 1, "campus": 1, "low": 2}

# Busy kinds that get the "buffer between blocks" padding around them.
PADDED_KINDS = {"class", "exam", "personal", "block", "gym", "course", "protected", "fixed"}


@dataclass(frozen=True)
class Busy:
    """Time that is already taken and must never be used for a new block."""

    start: datetime
    end: datetime
    kind: str = "fixed"  # 'class'|'exam'|'personal'|'routine'|'protected'|'course'|'block'|'gym'|'buffer'
    label: str = ""


@dataclass(frozen=True)
class Window:
    """A concrete window (on a specific day) when flexible work is allowed."""

    start: datetime
    end: datetime
    energy: str = "medium"


@dataclass(frozen=True)
class WeeklySlot:
    """A recurring weekly time range, e.g. Saturday 09:30–12:30 (Paris time)."""

    weekday: int
    start: time
    end: time

    def contains(self, start: datetime, end: datetime) -> bool:
        s, e = to_local(start), to_local(end)
        return s.weekday() == self.weekday and s.date() == e.date() and self.start <= s.time() and e.time() <= self.end

    def overlaps(self, start: datetime, end: datetime) -> bool:
        s, e = to_local(start), to_local(end)
        if s.weekday() != self.weekday:
            return False
        e_t = e.time() if e.date() == s.date() else time(23, 59, 59)
        return s.time() < self.end and self.start < e_t


@dataclass
class WorkItem:
    """Something flexible to place: (part of) a task with the minutes still to schedule."""

    key: str
    title: str
    minutes: int
    score: float
    task_id: int | None = None
    kind: str = "task"  # category of the task: homework, revision, course, backlog, gym…
    subject: str = ""
    deadline: datetime | None = None  # blocks must END by this
    earliest: datetime | None = None  # blocks must START after this
    preferred_date: date | None = None  # try this day first, then the closest days
    exact_start: datetime | None = None  # try exactly this time first (backlog-killer slots)
    preferred_slots: list[WeeklySlot] = field(default_factory=list)  # soft: tried first
    forbidden_slots: list[WeeklySlot] = field(default_factory=list)  # hard: never
    max_block: int | None = None  # overrides config.max_block_min
    min_chunk: int | None = None  # overrides config.min_chunk_min
    counts_toward_cap: bool = True
    tiny_step: str = ""
    # Placement order group (lower = placed first; exact-time items always go first):
    # 1 homework due within 48 h · 2 IE #2 weekday revision · 3 IE #1 weekday revision (it also has the weekend)
    # · 5 everything else · 9 "after the rest" (weekend leftover revision)
    rank: int = 5
    energy_days: bool = False  # try the days with the most high-energy free time first (weekday revision)


@dataclass
class PlacedBlock:
    """A block in a plan (newly placed or already existing)."""

    key: str
    title: str
    start: datetime
    end: datetime
    task_id: int | None = None
    kind: str = "task"
    score: float = 0.0
    tiny_step: str = ""
    energy: str = ""
    subject: str = ""
    block_id: int | None = None  # set for blocks that already exist in the DB
    locked: bool = False  # never bumped by a re-plan
    deadline: datetime | None = None
    counts_toward_cap: bool = True

    @property
    def minutes(self) -> int:
        return minutes_between(self.start, self.end)


@dataclass
class Unplaced:
    key: str
    title: str
    minutes: int
    task_id: int | None
    reason: str  # 'deadline' (can't fit before deadline) | 'no_room' (week is full)
    deadline: datetime | None = None


@dataclass
class SchedulerConfig:
    daily_cap_min: dict[int, int]  # weekday (0=Mon) -> minutes of real work allowed
    buffer_between_min: int = 10
    home_buffer_min: int = 15
    commute_min: int = 30
    max_block_min: int = 60
    min_chunk_min: int = 20
    granularity_min: int = 5  # block starts/lengths are multiples of 5 min
    # Days you stay on campus after the last class (library / after-gym windows):
    # the "getting home" buffer starts at this time instead of right after class.
    stay_until: dict = field(default_factory=dict)  # date -> aware datetime
    date_caps: dict = field(default_factory=dict)  # date -> cap that replaces the weekday cap (travel mode)
    earned_min: int | None = None  # the caps were cut to this daily allowance (engine/earned.py)

    def cap_for(self, d: date) -> int:
        return self.date_caps.get(d, self.daily_cap_min.get(d.weekday(), 0))


@dataclass
class ScheduleResult:
    blocks: list[PlacedBlock]
    unplaced: list[Unplaced]
    warnings: list[str]
    day_load: dict[date, int]  # planned work minutes per day (incl. existing blocks)
    day_cap: dict[date, int]

    @property
    def total_load(self) -> int:
        return sum(self.day_load.values())

    @property
    def total_cap(self) -> int:
        return sum(self.day_cap.values())
