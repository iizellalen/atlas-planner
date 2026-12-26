"""Courses v2: completion log, ordering, max active courses, real-duration learning,
prep / follow-up blocks around fixed-time courses, open-ended courses (a weekly time budget,
no length, you mark them done).

Called by planning.sync_all() before every proposal / re-plan.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from planner import settings
from planner.engine.courses import ModuleInfo, modules_for_week, target_for_pace, weekly_minutes_for_target
from planner.engine.scoring import corrected_minutes
from planner.engine.templates import default_tiny_step
from planner.models import Block, Course, CourseSession, Task
from planner.services.actionlog import log
from planner.timeutil import add_minutes, local_dt, parse_hhmm, week_days

MIN_DONE_MODULES = 2  # learn your real speed after 2 finished modules


def course_ratio(c: Course) -> float:
    """Your real speed on this course: real minutes ÷ estimated minutes of finished modules.

    1.3 = modules take you 30 % longer than planned. Needs 2 finished modules, clamped 0.5–2.
    """
    done = [m for m in c.modules if m.done and m.actual_minutes and m.est_minutes]
    if len(done) < MIN_DONE_MODULES:
        return 1.0
    r = sum(m.actual_minutes for m in done) / sum(m.est_minutes for m in done)
    return round(min(max(r, 0.5), 2.0), 2)


def remaining_real_minutes(c: Course) -> int:
    """Minutes left, corrected by your real speed on this course."""
    left = sum(m.est_minutes for m in c.modules if not m.done)
    return corrected_minutes(left, course_ratio(c)) if left else 0


def finish_estimate(c: Course, today: date) -> date:
    return target_for_pace(remaining_real_minutes(c), today, c.weekly_minutes)


def behind_fix(c: Course, today: date) -> dict | None:
    """When behind: the two ways out (raise the pace, or move the target date)."""
    if c.type != "self_paced" or not c.target_date:
        return None
    left = remaining_real_minutes(c)
    finish = target_for_pace(left, today, c.weekly_minutes)
    if left == 0 or finish <= c.target_date:
        return None
    return {"pace_needed": weekly_minutes_for_target(left, today, c.target_date), "new_target": finish}


def real_minutes(s: Session, c: Course) -> int:
    """Real minutes logged in the check-in on this course's blocks (✅ and 🟡)."""
    q = select(Block).join(Task).where(Task.course_id == c.id, Block.result.in_(["done", "half"]))
    return sum(b.actual_minutes or 0 for b in s.scalars(q))


def real_hours(c: Course) -> float:
    """Hours of real work: modules for a normal course, check-in minutes for an open-ended one (no modules)."""
    if c.open_ended:
        s = object_session(c)
        return round(real_minutes(s, c) / 60, 1) if s is not None else 0.0
    return round(sum(m.actual_minutes or 0 for m in c.modules) / 60, 1)


def week_progress(s: Session, c: Course, ws: date) -> tuple[int, int]:
    """(real minutes done this week, weekly budget) for an open-ended course."""
    ref = f"ongoing:{c.id}:{ws.isoformat()}"
    t = s.scalars(select(Task).where(Task.source_ref == ref)).first()
    done = sum(b.actual_minutes or 0 for b in t.blocks if b.result in ("done", "half")) if t else 0
    return done, c.weekly_minutes


def open_ended_weekly_total(s: Session) -> int:
    """Weekly minutes of all active open-ended courses (shown on the Courses page)."""
    q = select(Course).where(Course.open_ended.is_(True), Course.status == "active")
    return sum(c.weekly_minutes or 0 for c in s.scalars(q))


def mark_done(s: Session, course_id: int, now_dt: datetime) -> str | None:
    """You finished the course: done + completion date; open tasks and their unchecked blocks leave the plan."""
    c = s.get(Course, course_id)
    if c is None or c.status == "done":
        return None
    c.status, c.completed_at = "done", now_dt
    for t in s.scalars(select(Task).where(Task.course_id == c.id, Task.status == "open")):
        t.status = "dropped"
        for b in t.blocks:
            if b.state in ("proposed", "approved") and b.result is None:
                b.state = "dropped"
    s.flush()
    log(s, "course_done", {"course_id": c.id, "name": c.name, "real_hours": real_hours(c), "by": "you"})
    return c.name


def _complete_finished(s: Session, now_dt: datetime) -> None:
    for c in s.scalars(select(Course).where(Course.type == "self_paced", Course.status.in_(["active", "queued"]))):
        if c.modules and all(m.done for m in c.modules):
            c.status, c.completed_at = "done", now_dt
            log(s, "course_done", {"course_id": c.id, "name": c.name, "real_hours": real_hours(c)})


def _apply_order_and_limit(s: Session) -> None:
    """Only N self-paced courses active at once (default 2); a course set to start
    after another one waits until that one is done. Paused / archived are left alone."""
    limit = int(settings.get(s, "max_active_courses"))
    done_ids = {c.id for c in s.scalars(select(Course).where(Course.status == "done"))}
    pool = list(s.scalars(select(Course).where(Course.type == "self_paced", Course.status.in_(["active", "queued"]))))
    for c in [c for c in pool if c.open_ended]:  # a small fixed weekly budget: never counts toward the limit
        pool.remove(c)
        if c.status == "queued":
            log(s, "course_status", {"course_id": c.id, "from": c.status, "to": "active"})
            c.status = "active"
    pool.sort(key=lambda c: (c.status != "active", -c.priority, c.id))  # already-active first: no flip-flopping
    active = 0
    for c in pool:
        ready = c.after_course_id is None or c.after_course_id in done_ids
        want = "active" if ready and active < limit else "queued"
        if want == "active":
            active += 1
        if c.status != want:
            log(s, "course_status", {"course_id": c.id, "from": c.status, "to": want})
            c.status = want


def _module_tasks(s: Session) -> None:
    q = select(Course).where(Course.status == "active", Course.type == "self_paced", Course.open_ended.is_(False))
    for course in s.scalars(q):
        ratio = course_ratio(course)
        infos = [ModuleInfo(m.id, m.order, m.title, m.est_minutes, m.done) for m in course.modules]
        for m in modules_for_week(infos, course.weekly_minutes):
            if s.scalars(select(Task.id).where(Task.module_id == m.id)).first():
                continue
            minutes = corrected_minutes(m.est_minutes, ratio)  # your real speed on this course
            s.add(Task(
                title=f"{course.name} — {m.title}", category="course", subject=course.category or course.name,
                base_priority=course.priority, est_minutes=minutes, remaining_minutes=minutes,
                source="course", source_ref=f"module:{m.id}", course_id=course.id, module_id=m.id,
                tiny_step=default_tiny_step("course"),
            ))


def _prep_after_tasks(s: Session, ws: date) -> None:
    """Fixed-time course with prep / follow-up minutes -> one small task each, every week."""
    q = select(CourseSession).join(Course).where(Course.status == "active", Course.type == "fixed")
    for cs in s.scalars(q):
        for d in week_days(ws):
            if d.weekday() != cs.weekday or (cs.start_date and d < cs.start_date) or (cs.end_date and d > cs.end_date):
                continue
            start = local_dt(d, parse_hhmm(cs.start_time))
            end = add_minutes(start, cs.duration_min)
            for kind, minutes in (("prep", cs.prep_min or 0), ("after", cs.after_min or 0)):
                ref = f"{kind}:{cs.id}:{d.isoformat()}"
                if minutes <= 0 or s.scalars(select(Task.id).where(Task.source_ref == ref)).first():
                    continue
                s.add(Task(
                    title=f"{'Prep' if kind == 'prep' else 'Follow-up'} — {cs.course.name}",
                    category="course", subject=cs.course.category or cs.course.name, base_priority=cs.course.priority,
                    est_minutes=minutes, remaining_minutes=minutes, source="course", source_ref=ref,
                    course_id=cs.course_id, week_start=ws, preferred_date=d,
                    deadline=start if kind == "prep" else end + timedelta(days=2),
                    not_before=None if kind == "prep" else end,
                    tiny_step="Open last session's notes and read the headings (2 min)." if kind == "prep"
                    else "Rewrite the 3 key ideas from today's session from memory (3 min).",
                ))


def _ongoing_tasks(s: Session, ws: date) -> None:
    """Open-ended course -> ONE task per week with its weekly minutes (a weekly target like gym / backlog:
    unfinished minutes don't carry over; close_past_weekly_tasks marks it missed, no carry)."""
    q = select(Course).where(Course.status == "active", Course.open_ended.is_(True), Course.weekly_minutes > 0)
    for c in s.scalars(q):
        ref = f"ongoing:{c.id}:{ws.isoformat()}"
        if s.scalars(select(Task.id).where(Task.source_ref == ref)).first():
            continue
        s.add(Task(
            title=c.name, category="course", subject=c.category or c.name, base_priority=c.priority,
            est_minutes=c.weekly_minutes, remaining_minutes=c.weekly_minutes, week_start=ws,
            source="course", source_ref=ref, course_id=c.id, tiny_step=default_tiny_step("course"),
        ))
    s.flush()


def sync_courses(s: Session, ws: date, now_dt: datetime) -> None:
    _complete_finished(s, now_dt)
    _apply_order_and_limit(s)
    _module_tasks(s)
    _prep_after_tasks(s, ws)
    _ongoing_tasks(s, ws)


def delete_course(s: Session, course_id: int) -> str | None:
    """Delete a course and its modules / sessions. Its open tasks are dropped (and leave the plan);
    finished ones stay in your history, detached. Returns the name, or None if there was no such course."""
    c = s.get(Course, course_id)
    if c is None:
        return None
    for t in s.scalars(select(Task).where(Task.course_id == c.id)):
        if t.status == "open":
            t.status = "dropped"
            for b in t.blocks:
                if b.state in ("proposed", "approved") and b.result is None:
                    b.state = "dropped"
        t.course_id = t.module_id = None
    for other in s.scalars(select(Course).where(Course.after_course_id == c.id)):
        other.after_course_id = None
    name = c.name
    log(s, "delete_course", {"course_id": c.id, "name": name})
    s.delete(c)
    s.flush()
    return name
