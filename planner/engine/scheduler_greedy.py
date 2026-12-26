"""Greedy scheduler: put flexible work into free time, tightest deadline first.

How it works (in plain English):
1. Start from your energy windows (e.g. weeknights 19:30–22:30).
2. Remove everything fixed: classes, exams, meals, personal events, gym, already
   approved blocks — plus a 10-min buffer around them, and a "getting home"
   buffer (commute + 15 min) after the last class of the day.
3. Order the work: backlog-killer items that ask for an exact time first, then
   items with a deadline by least slack (free room before the deadline minus the
   minutes needed; score breaks ties), then items without a deadline by score.
   A stable id ends every tie: the same inputs always give the same plan.
4. For each item, cut it into chunks (≤ max block length, ≥ min chunk size) and
   put each chunk in the earliest suitable free spot:
     - never after its deadline (homework: the day before),
     - never over the daily capacity cap,
     - preferred slots first, forbidden slots never,
     - high-energy windows before medium/low ones on the same day,
     - one chunk of the same task per day, unless there's no other way.
5. Whatever doesn't fit is reported (overload warnings / next-week queue).

Fixed events are inputs only — the scheduler cannot move them.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from planner.engine.types import (
    ENERGY_RANK,
    PADDED_KINDS,
    Busy,
    PlacedBlock,
    ScheduleResult,
    SchedulerConfig,
    Unplaced,
    WeeklySlot,
    Window,
    WorkItem,
)
from planner.timeutil import (
    add_minutes,
    day_end,
    day_start,
    fmt_day,
    fmt_dt,
    fmt_minutes,
    local_date,
    local_dt,
    minutes_between,
    round_up,
    to_utc,
)

Segment = tuple[datetime, datetime, str]  # (start, end, energy) in UTC


# ---------------------------------------------------------------------------
# Interval helpers
# ---------------------------------------------------------------------------
def subtract(segments: list[Segment], cut_start: datetime, cut_end: datetime) -> list[Segment]:
    """Remove [cut_start, cut_end) from every segment."""
    out: list[Segment] = []
    for s, e, en in segments:
        if cut_end <= s or cut_start >= e:
            out.append((s, e, en))
            continue
        if s < cut_start:
            out.append((s, cut_start, en))
        if cut_end < e:
            out.append((cut_end, e, en))
    return out


def clip(segments: list[Segment], lo: datetime | None, hi: datetime | None) -> list[Segment]:
    out = []
    for s, e, en in segments:
        s2 = max(s, lo) if lo else s
        e2 = min(e, hi) if hi else e
        if s2 < e2:
            out.append((s2, e2, en))
    return out


def slot_on_day(slot: WeeklySlot, d: date) -> tuple[datetime, datetime] | None:
    """Concrete UTC range of a weekly slot on day d (None if wrong weekday)."""
    if d.weekday() != slot.weekday:
        return None
    return local_dt(d, slot.start), local_dt(d, slot.end)


def home_buffers(busy: list[Busy], cfg: SchedulerConfig) -> list[Busy]:
    """After the last class/exam of each day: commute + home buffer."""
    last_end: dict[date, datetime] = {}
    for b in busy:
        if b.kind in ("class", "exam"):
            d = local_date(b.end)
            if d not in last_end or b.end > last_end[d]:
                last_end[d] = to_utc(b.end)
    minutes = cfg.commute_min + cfg.home_buffer_min
    out = []
    for d, end in last_end.items():
        stay = cfg.stay_until.get(d)
        if stay is not None and stay > end:
            end = to_utc(stay)  # you study on campus first, then go home
        out.append(Busy(end, add_minutes(end, minutes), "buffer", "Getting home"))
    return out


def padded(b: Busy | PlacedBlock, buffer_min: int) -> tuple[datetime, datetime]:
    kind = b.kind if isinstance(b, Busy) else "block"
    if kind in PADDED_KINDS:
        return add_minutes(b.start, -buffer_min), add_minutes(b.end, buffer_min)
    return to_utc(b.start), to_utc(b.end)


def free_segments(
    windows: list[Window],
    busy: list[Busy],
    committed: list[PlacedBlock],
    cfg: SchedulerConfig,
    horizon_start: datetime | None = None,
    horizon_end: datetime | None = None,
) -> dict[date, list[Segment]]:
    """Free window time per Paris day, after removing busy time (+ buffers)."""
    segs: list[Segment] = [(to_utc(w.start), to_utc(w.end), w.energy) for w in windows]
    segs = clip(segs, horizon_start, horizon_end)
    all_busy = list(busy) + home_buffers(busy, cfg)
    for b in all_busy:
        a, z = padded(b, cfg.buffer_between_min)
        segs = subtract(segs, a, z)
    for pb in committed:
        a, z = padded(pb, cfg.buffer_between_min)
        segs = subtract(segs, a, z)
    by_day: dict[date, list[Segment]] = defaultdict(list)
    for s, e, en in segs:
        by_day[local_date(s)].append((s, e, en))
    return dict(by_day)


# ---------------------------------------------------------------------------
# Scheduler state
# ---------------------------------------------------------------------------
@dataclass
class _State:
    free: dict[date, list[Segment]]
    occupied: list[tuple[datetime, datetime]]
    load: dict[date, int]
    cap: dict[date, int]
    days: list[date]
    placed_days: dict[str, set[date]] = field(default_factory=lambda: defaultdict(set))
    day_energy: dict[date, tuple[int, int]] = field(default_factory=dict)  # (high-energy min, all min) free at the start

    def cap_left(self, d: date) -> int:
        return self.cap.get(d, 0) - self.load.get(d, 0)

    def reserve(self, block: PlacedBlock, buffer_min: int) -> None:
        a, z = padded(block, buffer_min)
        for d in (local_date(block.start) - timedelta(days=1), local_date(block.start), local_date(block.end)):
            if d in self.free:
                self.free[d] = subtract(self.free[d], a, z)
        self.occupied.append((a, z))
        if block.counts_toward_cap:
            d = local_date(block.start)
            self.load[d] = self.load.get(d, 0) + block.minutes




def _room_before_deadline(item: WorkItem, state: _State) -> int:
    """Free minutes this item could use before its deadline (day caps respected), on the starting state."""
    total = 0
    for d in _day_order(item, state):
        free = sum(minutes_between(s, e) for s, e, _ in _item_segments(item, d, state.free.get(d, []), False))
        total += min(free, state.cap.get(d, 0)) if item.counts_toward_cap else free
    return total


def _sort_key(item: WorkItem, state: _State):
    """Exact-time items first; then deadline items by least slack (room before the deadline minus
    the minutes needed), score breaking ties; then items without a deadline by score.
    The key (stable id) ends every tie, so the same inputs always give the same plan.
    `item.rank` groups come before all of that (urgent homework, then weekly revision, then the rest)."""
    if item.exact_start is not None:
        return (0, 0, 0, -item.score, item.key)
    if item.deadline is not None:
        return (item.rank, 1, _room_before_deadline(item, state) - item.minutes, -item.score, item.key)
    return (item.rank, 2, 0, -item.score, item.key)


def _day_order(item: WorkItem, state: _State) -> list[date]:
    ds = [
        d
        for d in state.days
        if (item.earliest is None or day_end(d) > item.earliest) and (item.deadline is None or day_start(d) < item.deadline)
    ]
    pref = item.preferred_date or (local_date(item.exact_start) if item.exact_start else None)
    if pref:
        ds.sort(key=lambda d: (abs((d - pref).days), d > pref))
    elif item.energy_days:  # most high-energy free time first (e.g. Thursday), then most free time
        ds.sort(key=lambda d: (-state.day_energy.get(d, (0, 0))[0], -state.day_energy.get(d, (0, 0))[1], d))
    return ds


def _day_energy(free: dict[date, list[Segment]], cap: dict[date, int] | None = None) -> dict[date, tuple[int, int]]:
    """(high-energy free minutes, usable free minutes) per day; usable = free time capped by the day's cap."""
    out = {}
    for d, segs in free.items():
        high = sum(minutes_between(s, e) for s, e, en in segs if en == "high")
        total = sum(minutes_between(s, e) for s, e, _ in segs)
        if cap is not None:
            total = min(total, cap.get(d, 0))
            high = min(high, total)
        out[d] = (high, total)
    return out


def _item_segments(item: WorkItem, d: date, segs: list[Segment], preferred_only: bool) -> list[Segment]:
    segs = clip(segs, item.earliest, item.deadline)
    if preferred_only and item.preferred_slots:
        ranges = [r for r in (slot_on_day(sl, d) for sl in item.preferred_slots) if r]
        inter: list[Segment] = []
        for a, z in ranges:
            inter += clip(segs, a, z)
        segs = inter
    for sl in item.forbidden_slots:
        r = slot_on_day(sl, d)
        if r:
            segs = subtract(segs, *r)
    return segs


def _chunk_target(remaining: int, max_block: int, gran: int) -> int:
    """Balanced chunks: 130 min with max 60 -> 45, 45, 40 (not 60, 60, 10)."""
    n = max(1, math.ceil(remaining / max_block))
    want = math.ceil(remaining / n / gran) * gran
    return min(want, max_block, remaining)


def _try_place(
    item: WorkItem,
    state: _State,
    cfg: SchedulerConfig,
    remaining: int,
    preferred_only: bool,
    allow_same_day: bool,
) -> PlacedBlock | None:
    gran = cfg.granularity_min
    max_block = item.max_block or cfg.max_block_min
    min_chunk = item.min_chunk or cfg.min_chunk_min
    want = _chunk_target(remaining, max_block, gran)
    min_size = min(min_chunk, remaining)

    for d in _day_order(item, state):
        if not allow_same_day and d in state.placed_days[item.key]:
            continue
        cap_left = state.cap_left(d) if item.counts_toward_cap else 10**6
        if cap_left < min_size:
            continue
        segs = _item_segments(item, d, state.free.get(d, []), preferred_only)
        segs.sort(key=lambda s: (ENERGY_RANK.get(s[2], 1), s[0]))
        # On this day: first spot where the WHOLE chunk fits (best energy, earliest);
        # otherwise the biggest partial spot — never a 20-min crumb when 2 h are free later.
        target = min(want, cap_left)
        candidates = []
        for s, e, energy in segs:
            start = round_up(s, gran)
            avail = minutes_between(start, e)
            candidates.append((start, avail, energy))
        full = [c for c in candidates if c[1] >= target]
        pool = full[:1] or sorted(candidates, key=lambda c: -c[1])
        for start, avail, energy in pool:
            size = min(want, avail, cap_left)
            size -= size % gran
            leftover = remaining - size
            if 0 < leftover < min_chunk and item.kind == "revision" and remaining <= min(avail, cap_left):
                size = remaining  # revision: one slightly longer block (still 1–4 h) instead of a crumb
            elif 0 < leftover < min_chunk:  # don't leave a silly 10-min crumb
                size = remaining - min_chunk
                size -= size % gran
            if size < min_size or size <= 0:
                continue
            return PlacedBlock(
                key=item.key,
                title=item.title,
                start=start,
                end=add_minutes(start, size),
                task_id=item.task_id,
                kind=item.kind,
                score=item.score,
                tiny_step=item.tiny_step,
                energy=energy,
                subject=item.subject,
                deadline=item.deadline,
                counts_toward_cap=item.counts_toward_cap,
            )
    return None


def _try_exact(item: WorkItem, state: _State, cfg: SchedulerConfig, horizon_start: datetime | None) -> PlacedBlock | None:
    """Backlog-killer slots: use exactly the chosen time if it's free."""
    assert item.exact_start is not None
    start = to_utc(item.exact_start)
    end = add_minutes(start, item.minutes)
    if horizon_start and start < horizon_start:
        return None
    if item.deadline and end > item.deadline:
        return None
    if any(start < z and a < end for a, z in state.occupied):
        return None
    d = local_date(start)
    if d not in state.cap:
        return None
    if item.counts_toward_cap and state.cap_left(d) < item.minutes:
        return None
    return PlacedBlock(
        key=item.key,
        title=item.title,
        start=start,
        end=end,
        task_id=item.task_id,
        kind=item.kind,
        score=item.score,
        tiny_step=item.tiny_step,
        energy="pinned",
        subject=item.subject,
        deadline=item.deadline,
        counts_toward_cap=item.counts_toward_cap,
    )


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------
def schedule(
    items: list[WorkItem],
    windows: list[Window],
    busy: list[Busy],
    cfg: SchedulerConfig,
    committed: list[PlacedBlock] | None = None,
    days: list[date] | None = None,
    horizon_start: datetime | None = None,
    horizon_end: datetime | None = None,
) -> ScheduleResult:
    """Place `items` into free time. `committed` = blocks already in the plan (they keep their place)."""
    committed = list(committed or [])
    if days is None:
        days = sorted({local_date(w.start) for w in windows})
    hs = round_up(horizon_start, cfg.granularity_min) if horizon_start else None

    state = _State(
        free=free_segments(windows, busy, committed, cfg, hs, horizon_end),
        occupied=[padded(b, cfg.buffer_between_min) for b in busy + home_buffers(busy, cfg)]
        + [padded(b, cfg.buffer_between_min) for b in committed],
        load={d: 0 for d in days},
        cap={d: cfg.cap_for(d) for d in days},
        days=list(days),
    )
    state.day_energy = _day_energy(state.free, state.cap)
    for b in committed:
        d = local_date(b.start)
        if b.counts_toward_cap and d in state.load:
            state.load[d] += b.minutes
        state.placed_days[b.key].add(d)

    placed: list[PlacedBlock] = []
    left: dict[str, int] = {}

    for item in sorted(items, key=lambda it: _sort_key(it, state)):
        remaining = item.minutes
        if item.exact_start is not None:
            blk = _try_exact(item, state, cfg, hs)
            if blk:
                placed.append(blk)
                state.reserve(blk, cfg.buffer_between_min)
                state.placed_days[item.key].add(local_date(blk.start))
                remaining -= blk.minutes
        # pass 1: preferred slots only · pass 2: anywhere, 1/day · pass 3: anywhere, same day ok
        for preferred_only, same_day in ((True, False), (False, False), (False, True)):
            if preferred_only and not item.preferred_slots:
                continue
            while remaining > 0:
                blk = _try_place(item, state, cfg, remaining, preferred_only, same_day)
                if blk is None:
                    break
                placed.append(blk)
                state.reserve(blk, cfg.buffer_between_min)
                state.placed_days[item.key].add(local_date(blk.start))
                remaining -= blk.minutes
        if remaining > 0:
            left[item.key] = remaining

    placed.sort(key=lambda b: b.start)
    return report(items, placed, left, days, dict(state.load), dict(state.cap), horizon_end)


def report(items: list[WorkItem], placed: list[PlacedBlock], left: dict[str, int], days: list[date],
           load: dict[date, int], cap: dict[date, int], horizon_end: datetime | None) -> ScheduleResult:
    """What didn't fit (unplaced + warnings). Shared with the CP-SAT solver."""
    unplaced: list[Unplaced] = []
    warnings: list[str] = []
    by_key = {i.key: i for i in items}
    for key, minutes in left.items():
        it = by_key[key]
        reason = "deadline" if it.deadline and (horizon_end is None or it.deadline <= horizon_end) else "no_room"
        unplaced.append(Unplaced(key, it.title, minutes, it.task_id, reason, it.deadline))
        if reason == "deadline":
            warnings.append(
                f"Overload: {fmt_minutes(minutes)} of “{it.title}” can't fit before {fmt_dt(it.deadline)}. "
                "Shrink it, drop something, or raise a daily cap."
            )
    queued = [u for u in unplaced if u.reason == "no_room"]
    if queued:
        total = sum(u.minutes for u in queued)
        warnings.append(f"{len(queued)} item(s) ({fmt_minutes(total)}) don't fit this week → next-week queue.")
    for d in days:
        if load.get(d, 0) > cap.get(d, 0) > 0:
            warnings.append(f"{fmt_day(d)} is over capacity: {fmt_minutes(load[d])} / {fmt_minutes(cap[d])}.")
    return ScheduleResult(blocks=placed, unplaced=unplaced, warnings=warnings, day_load=load, day_cap=cap)
