"""A plan that earns its size: the daily study allowance, computed from what was really finished.

The allowance of week W is replayed from the whole check-in history, so it is always the same for the same history:
- no allowance (the user's normal caps) until a week has a low done rate; then it starts at the minutes the user really did
  a day, and at least `start`;
- a week with done rate >= grow_at: +30 % the week after; in between: no change; low: -15 %, never under `start`;
- fewer than MIN_BLOCKS checked-in blocks over two weeks in a row = no evidence = normal caps again.
A weak week counts at once (a re-plan gets smaller); a good week counts from the next one."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from planner.engine.scoring import round5
from planner.engine.types import SchedulerConfig, Unplaced, WorkItem
from planner.timeutil import day_start, fmt_dt, fmt_minutes

MIN_BLOCKS = 5
GROW = 1.3
SHRINK = 0.85
LOW_RATE = 0.4
WEEK = timedelta(days=7)


@dataclass(frozen=True)
class Evidence:
    """Checked-in study blocks of a week (no gym, no travel days)."""

    checked: int = 0
    finished: int = 0
    planned_min: int = 0
    done_min: int = 0  # minutes really worked
    credit_min: int = 0  # planned minutes of finished blocks + worked minutes of half ones (finishing early is fine)
    days: frozenset[date] = frozenset()

    def __add__(self, o: Evidence) -> Evidence:
        return Evidence(self.checked + o.checked, self.finished + o.finished, self.planned_min + o.planned_min,
                        self.done_min + o.done_min, self.credit_min + o.credit_min, self.days | o.days)

    @property
    def rate(self) -> float:
        return self.credit_min / self.planned_min if self.planned_min else 0.0


def block_evidence(day: date, minutes: int, result: str, actual: int | None) -> Evidence:
    worked = max(actual or 0, 0)
    credit = minutes if result == "done" else min(worked, minutes) if result == "half" else 0
    return Evidence(1, int(result == "done"), minutes, worked, credit, frozenset([day]))


@dataclass(frozen=True)
class Allowance:
    level: int | None = None  # minutes a day; None = the user's normal caps
    basis: Evidence | None = None  # the check-ins that decided it last
    basis_week: date | None = None


def grown(level: int, max_cap: int) -> int:
    return min(round5(level * GROW), max(max_cap, level))


def step(level: int | None, ev: Evidence, start: int, grow_at: float, max_cap: int) -> int | None:
    """The allowance after a week with this evidence."""
    if ev.rate >= grow_at:
        return None if level is None else grown(level, max_cap)
    if ev.rate >= LOW_RATE:
        return level
    if level is None:
        return min(max(round5(ev.done_min / max(len(ev.days), 1)), start), max(max_cap, start))
    return max(round5(level * SHRINK), start)


def allowance(weeks: dict[date, Evidence], ws: date, current: date, start: int, grow_at: float,
              max_cap: int) -> Allowance:
    """The allowance of week `ws`; `current` = this week's Monday (later weeks have no evidence yet)."""
    if not weeks:
        return Allowance()
    out, pending, quiet = Allowance(), Evidence(), 0
    w = min(weeks)
    while w < min(ws, current + WEEK):
        pool = pending + weeks.get(w, Evidence())
        if pool.checked >= MIN_BLOCKS:
            out = Allowance(step(out.level, pool, start, grow_at, max_cap), pool, w)
            pending, quiet = Evidence(), 0
        else:
            pending, quiet = weeks.get(w, Evidence()), quiet + 1
            if quiet >= 2:
                out = Allowance()
        w += WEEK
    if w == ws and ws in weeks:  # the week itself, already under way: it can only make the plan lighter
        pool = pending + weeks[ws]
        if pool.checked >= MIN_BLOCKS:
            new = step(out.level, pool, start, grow_at, max_cap)
            if new is not None and (out.level is None or new < out.level):
                out = Allowance(new, pool, ws)
    return out


def limit_caps(cfg: SchedulerConfig, level: int) -> SchedulerConfig:
    """Every daily cap cut to the allowance (unchanged if the user's own caps are all smaller)."""
    if level < max(cfg.daily_cap_min.values(), default=0):
        cfg.daily_cap_min = {k: min(v, level) for k, v in cfg.daily_cap_min.items()}
        cfg.date_caps = {d: min(v, level) for d, v in cfg.date_caps.items()}
        cfg.earned_min = level
    return cfg


def room_after(room: dict[date, int], needs: list[tuple[int, datetime]]) -> dict[date, int]:
    """Minutes left per day once work due this week [(minutes, deadline)] took the earliest days it can use."""
    room = {d: max(m, 0) for d, m in sorted(room.items())}
    for minutes, deadline in sorted(needs, key=lambda n: n[1]):
        for d in room:
            if minutes <= 0 or day_start(d) >= deadline:
                break
            take = min(room[d], minutes)
            room[d] -= take
            minutes -= take
    return room


def share_blocks(units: int, first: int, second: int) -> tuple[int, int]:
    """`units` revision blocks for IE #1 and IE #2 (which want `first` / `second`): even, the odd one to IE #1."""
    a = min(first, (units + 1) // 2)
    b = min(second, units - a)
    return min(first, units - b), b


def left_out(items: list[WorkItem], unplaced: list[Unplaced]) -> list[str]:
    """At most two calm lines: every piece due this week by name, the rest as counts."""
    hard = {i.key for i in items if i.rank == 1}
    kinds = {i.key: i.kind for i in items}
    out = []
    due = [u for u in unplaced if u.key in hard]
    if due:
        out.append(due_line([(u.title, u.minutes, u.deadline) for u in due]))
    rest: dict[str, int] = {}
    for u in unplaced:
        if u.key not in hard:
            k = kinds.get(u.key, "other")
            rest[k] = rest.get(k, 0) + 1
    if rest:
        out.append("Lighter days this week, so these can wait: " + ", ".join(f"{n} {k}" for k, n in rest.items()) + ".")
    return out


def due_line(rows: list[tuple[str, int, datetime | None]]) -> str:
    names = ", ".join(f"“{t}” {fmt_minutes(m)}" + (f" (by {fmt_dt(d)})" if d else "") for t, m, d in rows)
    return (f"Left out, but due this week: {names}. Shrink it, move something, or use your full plan this week "
            "(Earned plan).")
