"""Create/update tasks, courses and exams (used by the pages and by demo data)."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner.engine.courses import split_total
from planner.models import Course, CourseSession, EnergyWindow, Event, Exam, Module, RecurringSlot, Task, Topic
from planner.quick_capture import ParsedCapture
from planner.services.actionlog import log
from planner.settings import DEFAULT_ENERGY_WINDOWS


def ensure_defaults(s: Session) -> None:
    """First run: default energy windows + a protected Sunday-review slot."""
    if s.scalars(select(EnergyWindow.id)).first() is None:
        for wd, a, b, lvl in DEFAULT_ENERGY_WINDOWS:
            s.add(EnergyWindow(weekday=wd, start_time=a, end_time=b, level=lvl))
    if s.scalars(select(RecurringSlot.id)).first() is None:
        s.add(RecurringSlot(kind="protected", title="Sunday review", weekday=6, start_time="18:00", duration_min=30))
    from planner.services import memory

    memory.seed(s)  # once: the user's exported memory + the planning preferences


def add_task(
    s: Session,
    title: str,
    subject: str = "",
    category: str = "other",
    deadline: datetime | None = None,
    est_minutes: int = 60,
    priority: int = 2,
    tiny_step: str = "",
    low_energy_version: str = "",
    source: str = "manual",
    carry_count: int = 0,
) -> Task:
    t = Task(
        title=title.strip(),
        subject=subject,
        category=category,
        deadline=deadline,
        est_minutes=est_minutes,
        remaining_minutes=est_minutes,
        base_priority=priority,
        tiny_step=tiny_step,
        low_energy_version=low_energy_version,
        source=source,
        carry_count=carry_count,
    )
    s.add(t)
    s.flush()
    log(s, "add_task", {"task_id": t.id, "title": t.title})
    return t


def add_task_from_capture(s: Session, p: ParsedCapture) -> Task:
    t = add_task(s, p.title, p.subject, p.category, p.deadline, p.est_minutes, p.priority, source="manual")
    t.goal_tag = p.goal_tag
    return t


def add_course(
    s: Session,
    name: str,
    type_: str = "self_paced",
    link: str = "",
    category: str = "",
    priority: int = 2,
    modules: list[tuple[str, int]] | None = None,
    total_minutes: int | None = None,
    module_minutes: int = 45,
    weekly_minutes: int = 60,
    target_date: date | None = None,
    start_date: date | None = None,
    max_session_min: int = 45,
    preferred_slots: list[dict] | None = None,
    forbidden_slots: list[dict] | None = None,
    sessions: list[dict] | None = None,
    open_ended: bool = False,
) -> Course:
    c = Course(
        name=name.strip(),
        type=type_,
        open_ended=open_ended and type_ == "self_paced",
        link=link,
        category=category,
        priority=priority,
        weekly_minutes=weekly_minutes,
        target_date=None if open_ended else target_date,
        start_date=start_date or date.today(),
        max_session_min=max_session_min,
        preferred_slots=preferred_slots or [],
        forbidden_slots=forbidden_slots or [],
    )
    s.add(c)
    s.flush()
    mods = [] if open_ended else (modules or (split_total(total_minutes, module_minutes, "Module") if total_minutes else []))
    for i, (title, minutes) in enumerate(mods):
        s.add(Module(course_id=c.id, order=i + 1, title=title, est_minutes=int(minutes)))
    for sess in sessions or []:
        s.add(CourseSession(course_id=c.id, **sess))
    log(s, "add_course", {"course_id": c.id, "name": c.name})
    s.flush()
    return c


def add_manual_exam(
    s: Session, title: str, subject: str, start: datetime, end: datetime, coefficient: float = 1.0
) -> Exam:
    """An exam that is not in ADE (e.g. announced in class). Creates a fixed event too."""
    ev = Event(
        source="manual",
        uid=f"manual-exam-{start.isoformat()}-{title[:40]}",
        title=title,
        subject=subject,
        kind="exam",
        start=start,
        end=end,
        is_fixed=True,
        is_exam=True,
    )
    s.add(ev)
    s.flush()
    ex = Exam(event_id=ev.id, title=title, subject=subject, date=start, coefficient=coefficient, status="confirmed")
    s.add(ex)
    s.flush()
    log(s, "add_exam", {"exam_id": ex.id, "title": title})
    return ex


def set_exam_status(s: Session, exam_id: int, status: str) -> None:
    ex = s.get(Exam, exam_id)
    if ex is None:
        return
    ex.status = status
    if ex.event_id:
        ev = s.get(Event, ex.event_id)
        if ev:
            ev.is_exam = status != "ignored"
    log(s, "exam_status", {"exam_id": exam_id, "status": status})


def set_topics(s: Session, exam_id: int, rows: list[tuple[str, int]]) -> None:
    """Replace the list of KEPT topics of an exam (the Exams page table), keeping progress of topics
    with the same name. Proposed (from email) and rejected topics are left alone."""
    ex = s.get(Exam, exam_id)
    if ex is None:
        return
    old = {t.name: t for t in ex.topics if t.status == "kept"}
    others = [t for t in ex.topics if t.status != "kept"]
    keep: list[Topic] = []
    for name, conf in rows:
        name = name.strip()
        if not name:
            continue
        t = old.pop(name, None) or Topic(exam_id=exam_id, name=name)
        t.confidence, t.rated = int(min(max(conf, 1), 5)), True
        keep.append(t)
    for t in old.values():  # topics you removed: detach their revision tasks first
        for task in s.scalars(select(Task).where(Task.topic_id == t.id)):
            task.topic_id = None
            if task.status == "open":
                task.status = "dropped"
    ex.topics = keep + others  # removed kept topics are deleted automatically (delete-orphan)
