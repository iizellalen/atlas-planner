"""Gym placement (Phase 1 rules).

- Weekly target (e.g. 3 sessions).
- Never within N hours of bedtime (default 2 h): the session must END before bedtime − 2 h.
- Prefer "light" days: fewer class hours, and not the day before / of an exam
  (we don't know the study load before scheduling, so class hours are the proxy).
- At least `min_days_between` rest days between sessions when possible, relaxed if the week is too full.
  (All combinations of days are tried — a week has only 7 days, so that's instant.)
- Gym doesn't count toward the study capacity cap, but it does occupy time.

Phase 2: splits (Push/Pull/Legs) with assign_splits(): the rotation continues
week after week, the same muscle group gets ≥ 48 h of rest, and no legs the day
before (or the day of) a long standing TP.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from itertools import combinations, permutations

from planner.engine.scheduler_greedy import clip, free_segments
from planner.engine.types import Busy, PlacedBlock, SchedulerConfig, Unplaced, Window, WorkItem
from planner.timeutil import add_minutes, local_date, minutes_between, round_up


def day_lightness(d: date, class_minutes: dict[date, int], exam_days: set[date]) -> int:
    """Lower = lighter = better for gym."""
    penalty = class_minutes.get(d, 0)
    if d in exam_days:
        penalty += 600
    if any((e - d).days == 1 for e in exam_days):
        penalty += 240
    return penalty


def plan_gym(
    sessions: list[WorkItem],
    days: list[date],
    gym_windows: list[Window],
    busy: list[Busy],
    committed: list[PlacedBlock],
    cfg: SchedulerConfig,
    bedtimes: dict[date, datetime],
    bedtime_gap_h: float = 2,
    class_minutes: dict[date, int] | None = None,
    exam_days: set[date] | None = None,
    min_days_between: int = 1,
    existing_gym_days: set[date] | None = None,
    horizon_start: datetime | None = None,
) -> tuple[list[PlacedBlock], list[Unplaced]]:
    """Return gym blocks for `sessions` (each WorkItem = one session) + those that didn't fit."""
    class_minutes = class_minutes or {}
    exam_days = exam_days or set()
    chosen_days: set[date] = set(existing_gym_days or set())
    placed: list[PlacedBlock] = []
    unplaced: list[Unplaced] = []
    hs = round_up(horizon_start, cfg.granularity_min) if horizon_start else None

    if not sessions:
        return [], []
    minutes = max(i.minutes for i in sessions)

    def find_slot(d: date) -> tuple[datetime, datetime] | None:
        """Earliest free gym slot on day d that ends ≥ N h before bedtime."""
        free = free_segments([w for w in gym_windows if local_date(w.start) == d], busy, committed, cfg, hs).get(d, [])
        latest_end = add_minutes(bedtimes[d], -bedtime_gap_h * 60) if d in bedtimes else None
        for s, e, _ in sorted(clip(free, None, latest_end)):
            start = round_up(s, cfg.granularity_min)
            if minutes_between(start, e) >= minutes:
                return start, add_minutes(start, minutes)
        return None

    slots = {d: find_slot(d) for d in days if d not in chosen_days}
    feasible = sorted(d for d, sl in slots.items() if sl)
    n = min(len(sessions), len(feasible))

    # Try every combination of n days (≤ 35 for a week) and keep the best one:
    # 1st: fewest "too close" pairs (rest-day rule), 2nd: lightest days in total.
    best: tuple | None = None
    for combo in combinations(feasible, n):
        all_days = sorted(set(combo) | chosen_days)
        too_close = sum(1 for a, b in zip(all_days, all_days[1:]) if (b - a).days <= min_days_between)
        cost = (too_close, sum(day_lightness(d, class_minutes, exam_days) for d in combo), combo)
        if best is None or cost < best:
            best = cost

    chosen = list(best[2]) if best else []
    for item, d in zip(sessions, chosen):
        start, end = slots[d]
        placed.append(
            PlacedBlock(
                key=item.key,
                title=item.title,
                start=start,
                end=end,
                task_id=item.task_id,
                kind="gym",
                score=item.score,
                tiny_step=item.tiny_step,
                energy="gym",
                counts_toward_cap=False,
            )
        )
    for item in sessions[len(chosen):]:
        unplaced.append(Unplaced(item.key, item.title, item.minutes, item.task_id, "no_room"))
    return placed, unplaced


def assign_splits(
    days: list[date],
    splits: list[str],
    start_index: int = 0,
    long_tp_days: set[date] | None = None,
    min_rest_h: int = 48,
    legs_name: str = "Legs",
) -> dict[date, str]:
    """Give each gym day a split (e.g. Push / Pull / Legs).

    - Follows your rotation (continuing from `start_index`) when possible.
    - Same split again needs ≥ 48 h (2 days) of rest.
    - No legs on the day of, or the day before, a long standing TP.
    Tries every order (≤ 6 for 3 sessions) and keeps the one with the fewest broken rules.
    """
    if not days or not splits:
        return {}
    days = sorted(days)
    long_tp_days = long_tp_days or set()
    wanted = [splits[(start_index + i) % len(splits)] for i in range(len(days))]
    best: tuple | None = None
    for order in set(permutations(wanted)):
        broken = 0
        for i, (d, sp) in enumerate(zip(days, order)):
            if sp == legs_name and (d in long_tp_days or (d + timedelta(days=1)) in long_tp_days):
                broken += 1
            for d2, sp2 in zip(days[i + 1 :], order[i + 1 :]):
                if sp2 == sp and (d2 - d).days * 24 < min_rest_h:
                    broken += 1
        moved = sum(1 for a, b in zip(order, wanted) if a != b)  # stay close to the rotation
        cost = (broken, moved, order)
        if best is None or cost < best:
            best = cost
    return dict(zip(days, best[2]))
