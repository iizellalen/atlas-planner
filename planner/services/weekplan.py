"""Claude writes the week, the algorithm checks it (`atlas week propose`).

Every block Claude sends goes through `planning.check_placement` (grid, allowed hours, fixed
events, other blocks — including the ones placed earlier in the same call) plus the planner
rules here: open task, in the future, inside the week, the day's cap, the task's minutes left.
Valid blocks become the PROPOSED week (pinned + locked, energy="claude"); invalid ones come back
with the reason so Claude fixes them (at most 2 fix rounds). Nothing is ever approved here: the user
approves the week in the app. The algorithm stays the fallback when Claude isn't available."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import settings
from planner.engine.types import SchedulerConfig
from planner.models import Block, Task
from planner.services import earned, planning
from planner.services.actionlog import log
from planner.timeutil import local_date, local_dt, parse_hhmm, to_local, week_start

CLAUDE = "claude"  # Block.energy marker for blocks Claude planned
MAX_CALLS = 3  # the first call + 2 fix rounds
CATS = [("revision", "Revision"), ("homework", "Homework"), ("course", "Courses"), ("gym", "Gym"), ("admin", "Admin")]

PLANNING_PROMPT = """WEEKLY PLANNING: you write next week's proposal; the planner checks it; the user approves it in the app.
1. `atlas tasks list`, `atlas exams list`, `atlas settings show` (caps, energy windows, meals, bedtime, gym target,
   revision budgets) and `atlas week show --next` (classes and events of next week are in "events").
2. Planning order: fixed events first; hard deadlines by least slack; then exam revision (weekly mode: IE #1 / IE #2
   budgets; lower topic confidence = more and earlier); then important reminders / admin; courses LAST, only with
   what's left. Protect the user's free time: at least one free evening and a buffer, don't fill every gap. Respect energy
   windows, daily caps, meals, bedtime and the gym target. Use the memory: plan what the user actually does, not an ideal.
   If it doesn't fit, say in the summary what you dropped.
3. Send it in ONE command, on the 5-minute grid, local Paris times:
   atlas week propose --json '{"week": "YYYY-MM-DD", "replace": true, "blocks": [
     {"task_id": 12, "start": "YYYY-MM-DDTHH:MM", "end": "YYYY-MM-DDTHH:MM", "why": "short reason"},
     {"new_task": {"title": "…", "category": "admin", "minutes": 30}, "start": "…", "end": "…", "why": "…"}]}'
   It answers which blocks were placed and which were rejected with the reason. Fix only the rejected ones and call
   it again WITHOUT "replace" (at most 2 fix rounds). Use single quotes around the JSON, no apostrophes inside it."""


def _parse_local(text: str) -> datetime:
    d, _, hm = str(text).replace(" ", "T").partition("T")
    return local_dt(date.fromisoformat(d), parse_hhmm(hm[:5]))


def planning_prompt(s: Session, now_dt: datetime) -> str:
    return PLANNING_PROMPT + earned.prompt_line(s, _planned_week(s, now_dt), now_dt)


def _day_minutes(s: Session, d: date) -> int:
    lo, hi = local_dt(d, parse_hhmm("00:00")), local_dt(d + timedelta(days=1), parse_hhmm("00:00"))
    q = select(Block).where(Block.state.in_(planning.WORK_STATES), Block.start >= lo, Block.start < hi)
    return sum(b.minutes for b in s.scalars(q) if b.kind != "gym")


def _open_minutes(t: Task) -> int:
    return sum(b.minutes for b in t.blocks if b.result is None and b.state in planning.WORK_STATES)


def clear_for_replace(s: Session, ws: date) -> int:
    """Remove the algorithm's proposal and Claude's earlier one; keep approved and hand-placed blocks."""
    n = 0
    for b in planning.week_blocks(s, ws, ("proposed",)):
        if b.result is None and (not b.locked or b.energy == CLAUDE):
            s.delete(b)
            n += 1
    s.flush()
    s.expire_all()
    return n


def propose(s: Session, payload: dict, now_dt: datetime) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("blocks"), list):
        raise ValueError('Send {"week": "YYYY-MM-DD", "replace": true|false, "blocks": [...]}.')
    try:
        ws = week_start(date.fromisoformat(str(payload.get("week"))))
    except ValueError:
        raise ValueError("week must be a date YYYY-MM-DD.") from None
    key = f"week_propose_round:{ws.isoformat()}"
    calls = 0 if payload.get("replace") else int(settings.get_kv(s, key, 0) or 0)
    if calls >= MAX_CALLS:
        raise ValueError("Two fix rounds used: approve or adjust in the app (say what's left in your summary).")
    if payload.get("replace"):
        clear_for_replace(s, ws)
    settings.set_kv(s, key, calls + 1)
    cfg = planning.scheduler_config(s, ws, now_dt)
    placed, rejected = [], []
    for i, raw in enumerate(payload["blocks"][:80]):
        try:
            placed.append(_place_one(s, ws, raw, now_dt, cfg))
        except ValueError as exc:
            rejected.append({"index": i, "reason": str(exc), "block": raw})
    log(s, "week_propose", {"week": ws.isoformat(), "placed": len(placed), "rejected": len(rejected)}, actor="claude")
    s.flush()
    left = earned.left_out_after_propose(s, ws, now_dt)
    return {**({"left_out": left} if left else {}),
            "ok": not rejected, "week": ws.isoformat(), "placed": placed, "rejected": rejected, "round": calls + 1,
            "note": "Proposed only: the user approves the week in the app." + (
                " Fix the rejected blocks and call again without replace." if rejected else "")}


def _place_one(s: Session, ws: date, raw: dict, now_dt: datetime, cfg: SchedulerConfig) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Each block is an object.")
    try:
        st, en = _parse_local(raw.get("start")), _parse_local(raw.get("end"))
    except (TypeError, ValueError):
        raise ValueError("start / end must be YYYY-MM-DDTHH:MM.") from None
    minutes = int((en - st).total_seconds() // 60)
    if minutes <= 0:
        raise ValueError("end must be after start.")
    d = local_date(st)
    if st <= now_dt:
        raise ValueError("That time has passed.")
    if not ws <= d < ws + timedelta(days=7):
        raise ValueError(f"{d.isoformat()} is not in the week of {ws.isoformat()}.")
    new = raw.get("new_task")
    if new is not None:
        if not (isinstance(new, dict) and str(new.get("title") or "").strip()):
            raise ValueError("new_task needs a title.")
        t = None
    else:
        t = s.get(Task, raw.get("task_id")) if isinstance(raw.get("task_id"), int) else None
        if t is None:
            raise ValueError(f"No task {raw.get('task_id')}: use an id from `atlas tasks list`, or new_task.")
        if t.status != "open":
            raise ValueError(f"Task {t.id} is not open")
    errors = planning.check_placement(s, st, minutes)
    if errors:
        raise ValueError("; ".join(errors))
    kind = (t.category if t else str(new.get("category") or "other"))
    if kind != "gym":
        cap = cfg.cap_for(d) if cfg.earned_min is not None else cfg.daily_cap_min.get(d.weekday(), 0)
        used = _day_minutes(s, d)
        if used + minutes > cap:
            raise ValueError(f"Over the daily cap on {d:%a %d/%m}: {used} + {minutes} min > {cap} min.")
    if t is not None:
        left = max(0, t.remaining_minutes - _open_minutes(t))
        if minutes > left:
            raise ValueError(f"Task {t.id} has only {left} min left to plan.")
    else:
        from planner.services import catalog

        t = catalog.add_task(s, str(new["title"]).strip()[:300], category=kind if kind in planning_categories() else "other",
                             est_minutes=int(new.get("minutes") or minutes), source="claude")
    b = Block(task_id=t.id, start=st, end=en, state="proposed", locked=True, pinned=True, kind=t.category,
              title=t.title, energy=CLAUDE, why=str(raw.get("why") or "")[:300], tiny_step=t.tiny_step or "")
    t.blocks.append(b)
    s.flush()
    return {"block_id": b.id, "task_id": t.id, "title": t.title, "start": f"{to_local(st):%Y-%m-%d %H:%M}",
            "minutes": minutes}


def planning_categories() -> set[str]:
    return {"homework", "revision", "course", "gym", "backlog", "admin", "project", "personal", "other"}


# ---------------------------------------------------------------- Claude's week vs the algorithm's
def _summary(blocks: list[Block]) -> tuple[dict[str, int], int]:
    mins: dict[str, int] = {}
    evenings_used = set()
    for b in blocks:
        cat = b.kind if b.kind in dict(CATS) else ("admin" if b.kind == "admin" else "other")
        mins[cat] = mins.get(cat, 0) + b.minutes
        if to_local(b.end).hour >= 19 or to_local(b.end).hour == 0:
            evenings_used.add(local_date(b.start))
    return mins, 7 - len(evenings_used)


def _h(m: int) -> str:
    return f"{m // 60}h{m % 60:02d}" if m % 60 else f"{m // 60}h"


def algorithm_diff(s: Session, ws: date, now_dt: datetime) -> list[str]:
    """≤ 5 lines comparing Claude's proposal with what the algorithm would make. Writes nothing."""
    mine = [b for b in planning.week_blocks(s, ws) if b.result is None]
    c_min, c_free = _summary(mine)
    nested = s.begin_nested()
    try:
        clear_for_replace(s, ws)
        planning.generate_proposal(s, ws, now_dt)
        algo = [b for b in planning.week_blocks(s, ws) if b.result is None]
        a_min, a_free = _summary(algo)
    finally:
        nested.rollback()
        s.expire_all()
    lines = []
    for cat, label in CATS + [("other", "Other")]:
        c, a = c_min.get(cat, 0), a_min.get(cat, 0)
        if c != a:
            lines.append(f"{label}: {_h(c)} (Claude) vs {_h(a)} (algorithm)")
    lines.append(f"Free evenings: {c_free} vs {a_free}")
    return lines[:5]


def after_weekly_run(s: Session, run, now_dt: datetime) -> None:
    """After the Sunday run: Claude's week + the diff, or the algorithm's week when Claude didn't plan."""
    ws = _planned_week(s, now_dt)
    claude_blocks = [b for b in planning.week_blocks(s, ws, ("proposed",)) if b.energy == CLAUDE]
    answer = dict(run.answer or {})
    if run.status == "ok" and claude_blocks:
        answer["week_diff"] = algorithm_diff(s, ws, now_dt)
    else:
        if not planning.week_blocks(s, ws, ("proposed",)):
            planning.generate_proposal(s, ws, now_dt)
        answer["week_diff"] = ["Algorithm's week (Claude unavailable or didn't plan): approve or adjust it in the app."]
        answer.setdefault("summary", [])
    run.answer = answer


def prepare_weekly(s: Session, now_dt: datetime) -> None:
    """Before the Sunday run: next week's revision / gym / course tasks exist, so Claude can plan them."""
    planning.sync_all(s, _planned_week(s, now_dt), now_dt)


def _planned_week(s: Session, now_dt: datetime) -> date:
    from planner.terminal import think

    return think.planned_week(now_dt, settings.get(s, "think_weekly"))
