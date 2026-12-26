"""CP-SAT scheduler (Google OR-Tools): the greedy plan, improved.

How it works (plain English):
1. Run the greedy scheduler first. Its plan is always valid, so it is the safety net
   AND the starting point ("hint") of the solver.
2. Cut each item into the same chunks (greedy's blocks + chunks for what didn't fit).
   For every chunk, list where it could go: the same free spots greedy uses
   (energy windows minus classes, meals, buffers, deadlines, forbidden slots…).
3. CP-SAT chooses a spot and a start time for each chunk. Hard rules: no overlap
   (with the 10-min buffer), daily caps, deadlines. Goal, in this order:
     - place as many minutes as possible, important tasks first,
     - then soft preferences: no block starting late at night, not two heavy
       blocks (homework / revision) in the same free stretch, not the same task
       twice on a day, high-energy windows for important work.
4. If OR-Tools isn't installed, finds nothing in time, or places fewer minutes than
   greedy, you get the greedy plan. Gym is planned before, by its own rules.

Backlog slots with an exact time keep greedy's placement.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta

from planner.engine.scheduler_greedy import (
    _chunk_target,
    _day_energy,
    _day_order,
    _State,
    _item_segments,
    free_segments,
    padded,
    report,
    schedule,
)
from planner.engine.types import Busy, PlacedBlock, ScheduleResult, SchedulerConfig, Window, WorkItem
from planner.timeutil import add_minutes, local_date, local_dt, round_up

HEAVY_KINDS = {"homework", "revision"}
BASE_VALUE = 100  # per placed minute: placing work always beats every soft penalty below
PENALTY_LATE = 300
PENALTY_HEAVY_PAIR = 150
PENALTY_SAME_DAY = 200
ENERGY_BONUS = {"high": 3, "campus": 1, "medium": 1, "low": 0}  # per minute, for important items only


def available() -> bool:
    try:
        import ortools.sat.python.cp_model  # noqa: F401
    except ImportError:
        return False
    return True


def _chunks(item: WorkItem, greedy_blocks: list[PlacedBlock], cfg: SchedulerConfig) -> list[tuple[int, PlacedBlock | None]]:
    """(minutes, greedy block used as hint) per chunk: greedy's blocks, then chunks for the rest."""
    out: list[tuple[int, PlacedBlock | None]] = [(b.minutes, b) for b in greedy_blocks]
    left = item.minutes - sum(b.minutes for b in greedy_blocks)
    max_block = item.max_block or cfg.max_block_min
    while left > 0:
        size = _chunk_target(left, max_block, cfg.granularity_min)
        out.append((size, None))
        left -= size
    return out


def schedule_cpsat(
    items: list[WorkItem],
    windows: list[Window],
    busy: list[Busy],
    cfg: SchedulerConfig,
    committed: list[PlacedBlock] | None = None,
    days: list[date] | None = None,
    horizon_start: datetime | None = None,
    horizon_end: datetime | None = None,
    time_limit_s: float = 5.0,
    late_after: time = time(21, 30),
) -> ScheduleResult:
    """Same inputs / output as scheduler_greedy.schedule()."""
    greedy = schedule(items, windows, busy, cfg, committed, days, horizon_start, horizon_end)
    if not items or not available():
        return greedy
    from ortools.sat.python import cp_model

    committed = list(committed or [])
    if days is None:
        days = sorted({local_date(w.start) for w in windows})
    gran = cfg.granularity_min
    hs = round_up(horizon_start, gran) if horizon_start else None
    by_key = {i.key: i for i in items}

    # Exact-time backlog blocks stay where greedy put them: they become fixed.
    pinned = [b for b in greedy.blocks if b.energy == "pinned"]
    free = free_segments(windows, busy, committed + pinned, cfg, hs, horizon_end)
    base_load: dict[date, int] = defaultdict(int)
    for b in committed + pinned:
        if b.counts_toward_cap:
            base_load[local_date(b.start)] += b.minutes

    # Time is counted in "grid steps" of `gran` minutes from t0.
    t0 = round_up(min(w.start for w in windows), gran) if windows else None
    if t0 is None:
        return greedy

    def step(dt: datetime) -> int:
        return int((dt - t0).total_seconds() // 60) // gran

    def ceil_step(dt: datetime) -> int:
        return step(round_up(dt, gran))

    m = cp_model.CpModel()
    intervals = []
    objective = []
    day_cap_terms: dict[date, list] = defaultdict(list)
    seg_heavy: dict[tuple, list] = defaultdict(list)
    item_day: dict[tuple[str, date], list] = defaultdict(list)
    chosen: list[tuple] = []  # (x, start_var, item, minutes, day, energy)
    buf = cfg.buffer_between_min // gran
    top_score = max(i.score for i in items) or 1.0

    order_state = _State(free=free, occupied=[], load={}, cap={}, days=list(days), day_energy=_day_energy(free, {d: cfg.cap_for(d) for d in days}))
    for item in items:
        mine = [b for b in greedy.blocks if b.key == item.key and b.energy != "pinned"]
        if item.exact_start is not None:
            done = sum(b.minutes for b in greedy.blocks if b.key == item.key and b.energy == "pinned")
            item = WorkItem(**{**item.__dict__, "minutes": item.minutes - done, "exact_start": None})
        important = item.score >= 0.5 * top_score
        value = BASE_VALUE + min(int(item.score * 5), 400)
        for minutes, hint in _chunks(item, mine, cfg):
            dur = minutes // gran
            if dur <= 0:
                continue
            options = []
            for d in _day_order(item, order_state):
                for seg in _item_segments(item, d, free.get(d, []), False):
                    lo, hi = ceil_step(seg[0]), step(seg[1]) - dur
                    if hi < lo:
                        continue
                    x = m.new_bool_var("")
                    s = m.new_int_var(lo, hi, "")
                    intervals.append(m.new_optional_interval_var(s, dur + buf, s + dur + buf, x, ""))
                    options.append(x)
                    gain = minutes * (value + (ENERGY_BONUS.get(seg[2], 0) if important else 0))
                    objective.append(gain * x)
                    late = step(local_dt(d, late_after))
                    if lo >= late:
                        objective.append(-PENALTY_LATE * x)
                    elif hi >= late:  # may start late: pay only if it does
                        is_late = m.new_bool_var("")
                        m.add_implication(is_late, x)
                        m.add(s < late).only_enforce_if([x, is_late.Not()])
                        objective.append(-PENALTY_LATE * is_late)
                    if item.counts_toward_cap:
                        day_cap_terms[d].append(minutes * x)
                    if item.kind in HEAVY_KINDS:
                        seg_heavy[(d, seg[0])].append(x)
                    item_day[(item.key, d)].append(x)
                    chosen.append((x, s, by_key[item.key], minutes, d, seg[2]))
                    if hint is not None and seg[0] <= hint.start < seg[1]:
                        m.add_hint(x, 1)
                        m.add_hint(s, step(hint.start))
                    else:
                        m.add_hint(x, 0)
            if options:
                m.add(sum(options) <= 1)  # a chunk goes in one place (or nowhere)

    m.add_no_overlap(intervals)
    for d, terms in day_cap_terms.items():
        m.add(sum(terms) <= max(cfg.cap_for(d) - base_load[d], 0))
    for group, penalty in ((seg_heavy, PENALTY_HEAVY_PAIR), (item_day, PENALTY_SAME_DAY)):
        for xs in group.values():
            if len(xs) > 1:
                extra = m.new_int_var(0, len(xs), "")
                m.add(extra >= sum(xs) - 1)
                objective.append(-penalty * extra)
    m.maximize(sum(objective))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit_s
    solver.parameters.num_workers = 8
    if solver.solve(m) not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return greedy

    placed = list(pinned)
    for x, s, item, minutes, _d, energy in chosen:
        if solver.value(x):
            start = t0 + timedelta(minutes=solver.value(s) * gran)
            placed.append(PlacedBlock(key=item.key, title=item.title, start=start, end=add_minutes(start, minutes),
                                      task_id=item.task_id, kind=item.kind, score=item.score, tiny_step=item.tiny_step,
                                      energy=energy, subject=item.subject, deadline=item.deadline,
                                      counts_toward_cap=item.counts_toward_cap))
    if sum(b.minutes for b in placed) < sum(b.minutes for b in greedy.blocks):
        return greedy  # never worse than greedy on minutes placed
    placed.sort(key=lambda b: b.start)
    load = {d: 0 for d in days}
    for b in committed + placed:  # placed includes the pinned backlog blocks
        if b.counts_toward_cap and local_date(b.start) in load:
            load[local_date(b.start)] += b.minutes
    left = {}
    for item in items:
        got = sum(b.minutes for b in placed if b.key == item.key)
        if got < item.minutes:
            left[item.key] = item.minutes - got
    return report(items, placed, left, list(days), load, {d: cfg.cap_for(d) for d in days}, horizon_end)


def check(result: ScheduleResult, busy: list[Busy], cfg: SchedulerConfig) -> list[str]:
    """Self-check used by the tests: overlaps with fixed time, overlaps between blocks, caps, deadlines."""
    errors = []
    for b in result.blocks:
        for f in busy:
            a, z = padded(f, cfg.buffer_between_min)
            if b.start < z and a < b.end:
                errors.append(f"{b.title} overlaps {f.label or f.kind}")
        if b.deadline and b.end > b.deadline:
            errors.append(f"{b.title} ends after its deadline")
    blocks = sorted(result.blocks, key=lambda b: b.start)
    for a, z in zip(blocks, blocks[1:]):
        if z.start < add_minutes(a.end, cfg.buffer_between_min):
            errors.append(f"{a.title} / {z.title} too close")
    for d, used in result.day_load.items():
        if used > result.day_cap.get(d, 0):
            errors.append(f"{d} over cap")
    return errors

