"""Night check-in math and "re-plan the rest of the week".

Check-in rules
--------------
✅ Done      -> remaining −= block minutes (or 0 if you tick "whole task finished").
🟡 Half      -> counts as NOT completed: the task stays open. You say how much of
               the block's work is left (¼ / ½ / ¾ / no idea = ½); only that part
               is rescheduled. Time spent is still logged.
❌ Not done  -> remaining unchanged.
🗑 Drop      -> task dropped.
Any Half / Not done -> carry_count += 1 (once per task per check-in) — this makes
the task's score compound: ×1.3 per carry, capped at ×3.
Anti-snowball: after 3 carries (since your last decision) the task stops being
auto-rescheduled and you choose: split / shrink / pin to a fixed time / drop.

Re-plan rules
-------------
1. Carried minutes first go into FREE time in the rest of the week.
2. If there's no room, the lowest-scored flexible blocks (never fixed events,
   never blocks you locked/moved, never gym) are pushed out — only if they score
   lower than the carried task AND the carried task gains at least `min_gain_min`
   minutes of useful time (Settings, default 30), unless it would otherwise miss
   its deadline. Pushed blocks are re-placed if possible, on their own day first.
3. Whatever still doesn't fit goes to the next-week queue.
4. Nothing is written until you approve the diff.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime

from planner.engine.earned import left_out
from planner.engine.scheduler_greedy import schedule
from planner.engine.scoring import needs_anti_snowball, round5
from planner.engine.types import Busy, PlacedBlock, SchedulerConfig, Unplaced, Window, WorkItem
from planner.timeutil import fmt_day, fmt_dt, fmt_minutes, local_date

FRACTION_CHOICES: dict[str, float] = {"¼ left": 0.25, "½ left": 0.5, "¾ left": 0.75, "no idea": 0.5}


# ---------------------------------------------------------------------------
# Check-in
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TaskState:
    remaining_minutes: int
    carry_count: int = 0
    status: str = "open"
    decided_at_carry: int = 0
    needs_decision: bool = False


@dataclass(frozen=True)
class BlockOutcome:
    block_minutes: int
    result: str  # 'done' | 'half' | 'missed' | 'dropped'
    fraction_left: float | None = None  # Half only; None = "no idea" = ½
    finished_task: bool = False  # Done only: "the whole task is finished"


def apply_checkin(
    task: TaskState, outcomes: list[BlockOutcome], weekly_task: bool = False, half_counts_as_done: bool = False
) -> TaskState:
    """New task state after checking in all of today's blocks of ONE task.

    weekly_task=True for gym / backlog-killer sessions: they don't compound
    (they're weekly targets — forgiving, no snowball).
    half_counts_as_done=True for gym: a short workout still counts for the week.
    """
    remaining = task.remaining_minutes
    status = task.status
    carried = False
    had_half = False

    if half_counts_as_done:
        outcomes = [BlockOutcome(o.block_minutes, "done", None, True) if o.result == "half" else o for o in outcomes]

    for o in outcomes:  # in block time order
        if o.result == "dropped":
            status = "dropped"
            break
        if o.result == "done":
            if o.finished_task:  # you said the whole task is finished: later blocks don't count
                return replace(task, remaining_minutes=0, status="done", needs_decision=False)
            remaining -= o.block_minutes
        elif o.result == "half":
            f = 0.5 if o.fraction_left is None else o.fraction_left
            done_part = o.block_minutes * (1 - f)
            left_of_block = o.block_minutes * f
            remaining = round5(max(remaining - done_part, left_of_block))
            carried = had_half = True
        elif o.result == "missed":
            carried = True
        else:
            raise ValueError(f"unknown result {o.result!r}")

    if status == "dropped":
        return replace(task, status="dropped", needs_decision=False)

    remaining = max(int(remaining), 0)
    if remaining == 0 and not had_half:  # all the work is done; a missed extra block doesn't reopen it
        return replace(task, remaining_minutes=0, status="done", needs_decision=False)
    if remaining == 0:  # a Half can never complete a task
        remaining = 5

    carry = task.carry_count + (1 if carried and not weekly_task else 0)
    decision = (not weekly_task) and needs_anti_snowball(carry, task.decided_at_carry)
    return replace(task, remaining_minutes=remaining, carry_count=carry, status="open", needs_decision=decision)


# ---------------------------------------------------------------------------
# Re-plan
# ---------------------------------------------------------------------------
@dataclass
class Change:
    action: str  # 'add' | 'move' | 'remove' | 'queue'
    title: str
    minutes: int
    task_id: int | None = None
    block_id: int | None = None
    old_start: datetime | None = None
    new_start: datetime | None = None
    new_end: datetime | None = None
    reason: str = ""

    def describe(self) -> str:
        if self.action == "add":
            return f"➕ {self.title} {fmt_minutes(self.minutes)} → {fmt_dt(self.new_start)}"
        if self.action == "move":
            return f"↔️ {self.title}: {fmt_dt(self.old_start)} → {fmt_dt(self.new_start)}" + (
                f" ({self.reason})" if self.reason else ""
            )
        if self.action == "remove":
            when = f" {fmt_dt(self.old_start)}" if self.old_start else ""
            return f"➖ {self.title}{when}" + (f" ({self.reason})" if self.reason else "")
        return f"⏭ {self.title} {fmt_minutes(self.minutes)} → next week" + (f" ({self.reason})" if self.reason else "")


@dataclass
class ReplanResult:
    changes: list[Change]
    new_blocks: list[PlacedBlock]
    moved: list[tuple[int, PlacedBlock]]  # (existing block id, new placement)
    removed_block_ids: list[int]
    queued: list[Unplaced]
    warnings: list[str]
    day_load_before: dict[date, int]
    day_load_after: dict[date, int]
    day_cap: dict[date, int]

    @property
    def is_empty(self) -> bool:
        return not self.changes

    def day_lines(self) -> list[str]:
        """'Fri now 2h30 / 2h30' for every day whose load changed."""
        out = []
        for d in sorted(set(self.day_load_before) | set(self.day_load_after)):
            b, a = self.day_load_before.get(d, 0), self.day_load_after.get(d, 0)
            if a != b:
                cap = self.day_cap.get(d, 0)
                flag = " ⚠️ full" if cap and a >= cap else ""
                out.append(f"{fmt_day(d)} now {fmt_minutes(a)} / {fmt_minutes(cap)}{flag}")
        return out


def _loads(blocks: list[PlacedBlock]) -> dict[date, int]:
    out: dict[date, int] = {}
    for b in blocks:
        if b.counts_toward_cap:
            d = local_date(b.start)
            out[d] = out.get(d, 0) + b.minutes
    return out


def _as_item(b: PlacedBlock) -> WorkItem:
    return WorkItem(
        key=b.key,
        title=b.title,
        minutes=b.minutes,
        score=b.score,
        task_id=b.task_id,
        kind=b.kind,
        subject=b.subject,
        deadline=b.deadline,
        tiny_step=b.tiny_step,
        counts_toward_cap=b.counts_toward_cap,
    )


def replan(
    carried: list[WorkItem],
    existing: list[PlacedBlock],
    windows: list[Window],
    busy: list[Busy],
    cfg: SchedulerConfig,
    days: list[date],
    horizon_start: datetime,
    horizon_end: datetime,
    obsolete_block_ids: list[int] | None = None,
    extras: list[WorkItem] | None = None,
    min_gain_min: int = 30,
) -> ReplanResult:
    """Re-plan the rest of the week.

    carried   : minutes from today's Half / Not done (may push out lower-scored blocks)
    existing  : future blocks already in the plan (with block_id)
    obsolete  : future blocks that are no longer needed (task finished / dropped)
    extras    : other open work (new tasks…) — only fills FREE time, never pushes anything
    min_gain_min : an approved block is only pushed out if that gives the carried task at least
                   this many minutes (or saves its deadline). Not worth asking you otherwise.
    """
    obsolete = set(obsolete_block_ids or [])
    extras = extras or []
    changes: list[Change] = []
    removed: list[int] = []

    for b in existing:
        if b.block_id in obsolete:
            removed.append(b.block_id)
            changes.append(Change("remove", b.title, b.minutes, b.task_id, b.block_id, b.start, reason="not needed anymore"))
    kept = [b for b in existing if b.block_id not in obsolete]

    def run(items: list[WorkItem], committed: list[PlacedBlock]):
        return schedule(items, windows, busy, cfg, committed, days, horizon_start, horizon_end)

    # 1) carried work into free time
    first = run(carried, kept)
    new_blocks = list(first.blocks)
    warnings: list[str] = []
    queued: list[Unplaced] = []
    bumped: list[PlacedBlock] = []
    items_by_key = {i.key: i for i in carried}

    # 2) no room -> push out lower-scored flexible blocks
    for u in sorted(first.unplaced, key=lambda u: -items_by_key[u.key].score):
        item = items_by_key[u.key]
        remaining = u.minutes
        victims = sorted(
            (
                b
                for b in kept
                if b not in bumped and not b.locked and b.kind != "gym" and b.score < item.score and b.task_id != item.task_id
            ),
            key=lambda b: (b.score, b.start),
        )
        for v in victims:
            if remaining <= 0:
                break
            committed = [b for b in kept if b is not v and b not in bumped] + new_blocks
            trial = run([replace(item, minutes=remaining)], committed)
            got = sum(b.minutes for b in trial.blocks)
            saves_deadline = u.reason == "deadline"
            if got > 0 and (got >= min_gain_min or saves_deadline):
                bumped.append(v)
                new_blocks += trial.blocks
                remaining -= got
        if remaining > 0:
            q = replace(u, minutes=remaining)
            queued.append(q)
            if q.reason == "deadline" and q.deadline:
                warnings.append(
                    f"Overload: {fmt_minutes(remaining)} of “{q.title}” can't fit before {fmt_dt(q.deadline)} "
                    "even after pushing lighter blocks. Shrink it or decide what to drop."
                )

    small = cfg.earned_min is not None  # lighter days on purpose: one or two calm lines instead of one per item
    not_fitting = list(queued)

    # 3) try to re-place pushed-out blocks
    moved: list[tuple[int, PlacedBlock]] = []
    for v in bumped:
        committed = [b for b in kept if b not in bumped] + new_blocks + [m for _, m in moved]
        trial = run([replace(_as_item(v), preferred_date=local_date(v.start))], committed)  # own day first
        if len(trial.blocks) == 1 and trial.blocks[0].minutes == v.minutes:
            nb = replace(trial.blocks[0], block_id=v.block_id)
            moved.append((v.block_id, nb))
            changes.append(Change("move", v.title, v.minutes, v.task_id, v.block_id, v.start, nb.start, nb.end, "made room"))
        else:
            removed.append(v.block_id)
            queued.append(Unplaced(v.key, v.title, v.minutes, v.task_id, "no_room", v.deadline))
            changes.append(Change("remove", v.title, v.minutes, v.task_id, v.block_id, v.start, reason="pushed out"))

    # 4) extras: free time only, never pushing anything
    if extras:
        committed = [b for b in kept if b not in bumped] + new_blocks + [m for _, m in moved]
        ex = run(extras, committed)
        new_blocks += ex.blocks
        not_fitting += ex.unplaced
        if ex.unplaced:
            names = ", ".join(f"“{u.title}” ({fmt_minutes(u.minutes)})" for u in ex.unplaced[:4])
            more = f" and {len(ex.unplaced) - 4} more" if len(ex.unplaced) > 4 else ""
            warnings.append(f"Not in this re-plan, they don't fit in the free time left: {names}{more}. "
                            "They wait for next week's draft.")

    for b in new_blocks:
        changes.append(Change("add", b.title, b.minutes, b.task_id, new_start=b.start, new_end=b.end))
    for q in queued:
        changes.append(Change("queue", q.title, q.minutes, q.task_id, reason="no room this week"))

    final = [b for b in kept if b not in bumped] + new_blocks + [m for _, m in moved]
    order = {"remove": 0, "move": 1, "add": 2, "queue": 3}
    changes.sort(key=lambda c: (order[c.action], c.new_start or c.old_start or horizon_end))
    if small:
        warnings = left_out(carried + extras, not_fitting)
    else:
        warnings += [w for w in first.warnings if "over capacity" in w]
    return ReplanResult(
        changes=changes,
        new_blocks=new_blocks,
        moved=moved,
        removed_block_ids=removed,
        queued=queued,
        warnings=warnings,
        day_load_before=_loads(existing),
        day_load_after=_loads(final),
        day_cap=first.day_cap,
    )
