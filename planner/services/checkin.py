"""Night check-in, re-plan proposal, and anti-snowball decisions (DB side)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import settings
from planner.engine.gym import plan_gym
from planner.engine.replan import BlockOutcome, Change, ReplanResult, TaskState, apply_checkin, replan
from planner.engine.types import Busy, PlacedBlock
from planner.models import Block, Module, Task, Topic
from planner.services import planning
from planner.services.actionlog import log
from planner.timeutil import add_minutes, day_end, day_start, local_date, now, to_local, week_start


@dataclass
class CheckinEntry:
    block_id: int
    result: str  # 'done'|'half'|'low'|'missed'|'dropped'   ('low' = did the low-energy version = Half)
    actual_minutes: int | None = None
    fraction_left: float | None = None
    finished_task: bool = False
    note: str = ""
    confidence: int | None = None  # revision blocks: how well do you know the topic now (1–5)?


def validate_entries(s: Session, entries: list[CheckinEntry]) -> list[str]:
    """Problems to fix before saving (empty = OK).

    Commitment toggle: skipping a big-rock block (❌ / 🗑) needs a written reason."""
    if not settings.get(s, "commitment_reason_required"):
        return []
    errors = []
    for e in entries:
        b = s.get(Block, e.block_id)
        if b and b.task and b.task.committed and e.result in ("missed", "dropped") and not e.note.strip():
            errors.append(f"“{b.title}” is a big rock: write one line on why you skip it.")
    return errors


def focus_minutes(b: Block, now_dt: datetime | None = None) -> int | None:
    """Minutes measured by the focus timer for this block (None if not used)."""
    total = b.focus_total_seconds(now_dt or now())
    return round(total / 60) if total >= 60 else None


def blocks_for_day(s: Session, d: date) -> list[Block]:
    """Approved blocks of a day (Paris), in time order."""
    q = (
        select(Block)
        .where(Block.state == "approved", Block.start >= day_start(d), Block.start < day_end(d))
        .order_by(Block.start)
    )
    return list(s.scalars(q))


def submit_checkin(s: Session, entries: list[CheckinEntry], now_dt: datetime | None = None) -> list[str]:
    """Save results and update tasks. Returns a short human summary."""
    now_dt = now_dt or now()
    by_task: dict[int, list[tuple[Block, CheckinEntry]]] = defaultdict(list)
    for e in entries:
        b = s.get(Block, e.block_id)
        if b is None:
            continue
        if e.result == "low":  # the low-energy version counts as a Half
            e.result = "half"
            e.fraction_left = e.fraction_left if e.fraction_left is not None else 0.5
            e.note = ("low-energy version. " + e.note).strip()
        if e.actual_minutes is None:
            e.actual_minutes = focus_minutes(b, now_dt) if e.result in ("done", "half") else None
        by_task[b.task_id].append((b, e))

    summary = []
    for task_id, pairs in by_task.items():
        task = s.get(Task, task_id)
        pairs.sort(key=lambda p: (p[0].start, p[0].id))  # "finished" ignores LATER blocks
        before = TaskState(task.remaining_minutes, task.carry_count, task.status, task.decided_at_carry, task.needs_decision)
        outcomes = [BlockOutcome(b.minutes, e.result, e.fraction_left, e.finished_task) for b, e in pairs]
        after = apply_checkin(
            before, outcomes, weekly_task=task.week_start is not None, half_counts_as_done=task.category == "gym"
        )

        for b, e in pairs:
            b.result = e.result
            b.fraction_left = e.fraction_left if e.result == "half" else None
            if e.actual_minutes is not None:
                b.actual_minutes = e.actual_minutes
            elif e.result == "done":
                b.actual_minutes = b.minutes
            elif e.result == "half":
                b.actual_minutes = int(b.minutes * (1 - (e.fraction_left or 0.5)))
            else:
                b.actual_minutes = 0
            b.check_in_response = e.note
            b.checked_in_at = now_dt
            if b.focus_started_at:  # stop a running focus timer
                b.focus_seconds = b.focus_total_seconds(now_dt)
                b.focus_started_at = None
            if e.confidence and task.topic_id:
                b.confidence_rating = max(1, min(int(e.confidence), 5))
                topic = s.get(Topic, task.topic_id)
                if topic:
                    # weak topic -> more & closer sessions next time the plan is made
                    topic.confidence = b.confidence_rating

        task.remaining_minutes = after.remaining_minutes
        task.carry_count = after.carry_count
        task.needs_decision = after.needs_decision
        if after.status != task.status:
            task.status = after.status
            if after.status == "done":
                task.done_at = now_dt
        # side effects on courses / exams
        if task.module_id:
            mod = s.get(Module, task.module_id)
            if mod:
                mod.actual_minutes += sum(b.actual_minutes or 0 for b, _ in pairs)
                if task.status == "done":
                    mod.done, mod.done_at = True, now_dt
        if task.topic_id and task.status == "done":
            topic = s.get(Topic, task.topic_id)
            if topic:
                topic.sessions_done += 1

        word = {"done": "✅ done", "dropped": "🗑 dropped"}.get(task.status, "stays open")
        extra = f" — {task.remaining_minutes} min left, carried ×{task.carry_count}" if task.status == "open" else ""
        flag = " ⚠️ needs your decision (carried 3×)" if task.needs_decision else ""
        summary.append(f"{task.title}: {word}{extra}{flag}")
        log(
            s,
            "checkin",
            {"task_id": task.id, "results": [e.result for _, e in pairs], "before": before.__dict__, "after": after.__dict__,
             "confidence": [e.confidence for _, e in pairs if e.confidence]},
        )
    s.flush()
    return summary


# ---------------------------------------------------------------------------
# Re-plan the rest of the week
# ---------------------------------------------------------------------------
@dataclass
class ReplanProposal:
    week_start: date
    result: ReplanResult
    gym_new: list[PlacedBlock]

    def lines(self) -> list[str]:
        return [c.describe() for c in self.result.changes]


def propose_replan(s: Session, now_dt: datetime | None = None, from_dt: datetime | None = None) -> ReplanProposal:
    """Compute (don't write) the re-plan for the rest of the current week.
    `from_dt`: place nothing before this time (e.g. tomorrow, when you're overwhelmed)."""
    now_dt = now_dt or now()
    ws = week_start(local_date(now_dt))
    planning.sync_all(s, ws, now_dt)
    ctx = planning.build_context(s, ws, now_dt, from_dt)
    ratios = planning.estimate_ratios(s)

    week = planning.week_blocks(s, ws, ("approved",))
    future = [b for b in week if b.result is None and b.start >= ctx.horizon_start]
    past_or_now = [b for b in week if b not in future]
    obsolete = [b.id for b in future if b.task.status in ("done", "dropped", "missed")]
    existing = [planning.block_to_placed(b, s, now_dt) for b in future]
    # Past blocks still count toward today's capacity:
    committed_past = [planning.block_to_placed(b, s, now_dt) for b in past_or_now]

    carried, extras = [], []
    for t in planning.plannable_tasks(s, ws, now_dt):
        m = planning.schedulable_minutes(t, ws, ratios)
        if m <= 0:
            continue
        item = planning.task_item(t, s, m, now_dt)
        (carried if t.carry_count > 0 else extras).append(item)

    # Missed gym sessions: try to put them somewhere else this week.
    gym_new: list[PlacedBlock] = []
    if settings.get(s, "gym_enabled"):
        gym_tasks = [
            t
            for t in s.scalars(select(Task).where(Task.category == "gym", Task.week_start == ws, Task.status == "open"))
            if planning.scheduled_minutes(t) == 0 and planning.excluded_minutes(t, ws) == 0
        ]
        if gym_tasks:
            used_days = {local_date(b.start) for b in week if b.kind == "gym" and b.result in (None, "done", "half")}
            gym_new, _ = plan_gym(
                [planning.task_item(t, s, t.remaining_minutes, now_dt) for t in gym_tasks],
                ctx.days,
                planning.gym_windows(s, ctx.days),
                ctx.busy,
                existing + committed_past,
                ctx.cfg,
                planning.bedtimes(s, ctx.days),
                float(settings.get(s, "gym_bedtime_gap_h")),
                min_days_between=0,
                existing_gym_days=used_days,
                horizon_start=ctx.horizon_start,
            )

    busy = ctx.busy + [Busy(g.start, g.end, "gym", g.title) for g in gym_new]
    # Past blocks' minutes must still count toward their day's cap -> pass them as
    # existing blocks, locked so they can never be "pushed out".
    for p in committed_past:
        p.locked = True
    result = replan(
        carried,
        existing + committed_past,
        ctx.windows,
        busy,
        ctx.cfg,
        ctx.days,
        ctx.horizon_start,
        ctx.end,
        obsolete_block_ids=obsolete,
        extras=extras,
        min_gain_min=int(settings.get(s, "replan_min_gain_min")),
    )
    for g in gym_new:
        result.changes.insert(0, Change("add", g.title, g.minutes, g.task_id, new_start=g.start, new_end=g.end))
    return ReplanProposal(ws, result, gym_new)


def apply_replan(s: Session, proposal: ReplanProposal) -> int:
    """Write an approved re-plan. Returns the number of changes applied."""
    r = proposal.result
    planning.snapshot_week(s, proposal.week_start, "before_replan")  # so you can undo it (History page)
    n = 0
    for p in proposal.gym_new + r.new_blocks:
        s.add(planning._new_block(p, state="approved"))
        n += 1
    for block_id, p in r.moved:
        b = s.get(Block, block_id)
        if b:
            b.start, b.end = p.start, p.end
            n += 1
    for block_id in r.removed_block_ids:
        b = s.get(Block, block_id)
        if b and b.result is None:
            b.state = "removed"
            n += 1
    log(
        s,
        "apply_replan",
        {
            "week": proposal.week_start.isoformat(),
            "added": len(r.new_blocks) + len(proposal.gym_new),
            "moved": [m[0] for m in r.moved],
            "removed": r.removed_block_ids,
            "lines": proposal.lines(),
        },
    )
    s.flush()
    return n


# ---------------------------------------------------------------------------
# Anti-snowball decisions
# ---------------------------------------------------------------------------
def tasks_needing_decision(s: Session) -> list[Task]:
    return list(s.scalars(select(Task).where(Task.status == "open", Task.needs_decision.is_(True))))


def resolve_snowball(
    s: Session,
    task_id: int,
    choice: str,
    new_minutes: int | None = None,
    pin_start: datetime | None = None,
) -> str:
    """choice: 'split' | 'shrink' | 'pin' | 'drop'. Returns a message."""
    t = s.get(Task, task_id)
    if t is None:
        return "Task not found."
    t.needs_decision = False
    t.decided_at_carry = t.carry_count
    if choice == "drop":
        t.status = "dropped"
        msg = f"Dropped “{t.title}”."
    elif choice == "split":
        half = max(5, (t.remaining_minutes // 2) // 5 * 5)
        rest = max(5, t.remaining_minutes - half)
        part2 = Task(
            title=f"{t.title} (part 2)",
            subject=t.subject,
            category=t.category,
            deadline=t.deadline,
            base_priority=t.base_priority,
            est_minutes=rest,
            remaining_minutes=rest,
            carry_count=t.carry_count,
            decided_at_carry=t.carry_count,
            source=t.source,
            source_ref=f"{t.source_ref}:split" if t.source_ref else "",
            tiny_step=t.tiny_step,
            course_id=t.course_id,
            exam_id=t.exam_id,
            goal_tag=t.goal_tag,
        )
        t.title = f"{t.title} (part 1)"
        t.remaining_minutes = half
        s.add(part2)
        msg = f"Split into two parts of {half} and {rest} min."
    elif choice == "shrink":
        if not new_minutes or new_minutes <= 0:
            return "Give a new (smaller) number of minutes."
        t.remaining_minutes = new_minutes
        msg = f"Shrunk to {new_minutes} min."
    elif choice == "pin":
        if pin_start is None:
            return "Choose a time to pin it to."
        minutes = new_minutes or min(t.remaining_minutes, 90)
        errors = planning.check_placement(s, pin_start, minutes)
        if errors:
            t.needs_decision = True
            t.decided_at_carry = t.carry_count - 3
            return "Can't pin there: " + "; ".join(errors)
        s.add(
            Block(
                task_id=t.id,
                start=pin_start,
                end=add_minutes(pin_start, minutes),
                state="approved",
                locked=True,
                pinned=True,
                kind=t.category,
                title=t.title,
                tiny_step=t.tiny_step,
                energy="pinned",
            )
        )
        msg = "Pinned to a fixed time (approved, never pushed out)."
    else:
        return f"Unknown choice {choice!r}"
    log(s, "anti_snowball", {"task_id": task_id, "choice": choice})
    return msg


def default_checkin_day(now_dt: datetime | None = None) -> date:
    """Before noon you're probably checking in for yesterday."""
    local_now = to_local(now_dt or now())
    return local_now.date() - timedelta(days=1) if local_now.hour < 12 else local_now.date()
