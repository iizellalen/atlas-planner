"""Week planning: build engine inputs from the DB, generate a proposal, approve it,
and let you accept / move / drop single blocks.

Nothing here touches your real calendar. "Approve week" only marks blocks as
approved in the database; exporting the .ics is a separate, explicit step.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import config, settings
from planner.engine import campus, crunch
from planner.engine.earned import left_out
from planner.engine.gym import assign_splits
from planner.engine.habits import never_miss_twice
from planner.engine.week_templates import apply_caps, resolve, suggest
from planner.engine.gym import plan_gym
from planner.engine.revision import revision_dates, session_plan, sessions_for_confidence
from planner.engine.scheduler_greedy import schedule
from planner.engine.scoring import correction_ratio, corrected_minutes, score
from planner.engine.templates import default_tiny_step
from planner.engine.types import (
    Busy,
    PlacedBlock,
    ScheduleResult,
    SchedulerConfig,
    Unplaced,
    WeeklySlot,
    Window,
    WorkItem,
)
from planner.export.ics_export import ExportBlock, ExportDeadline, blocks_to_ics
from planner.models import (
    Block,
    Course,
    CourseSession,
    EnergyWindow,
    Event,
    Exam,
    IfThen,
    PlanVersion,
    RecurringSlot,
    Task,
)
from planner.services import earned
from planner.services.actionlog import log
from planner.timeutil import (
    add_minutes,
    day_end,
    day_start,
    fmt_day,
    fmt_hhmm,
    fmt_minutes,
    local_date,
    local_dt,
    now,
    parse_hhmm,
    to_local,
    to_local as to_local_dt,
    week_days,
    week_start as week_start_of,
)

WORK_STATES = ("proposed", "approved")


# ---------------------------------------------------------------------------
# Inputs for the engine
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Week templates (normal / exam / holiday) and exam crunch
# ---------------------------------------------------------------------------
def week_template_name(s: Session, ws: date | None) -> str:
    """The template you picked for week ws on the Week page ('normal' if none)."""
    if ws is None:
        return "normal"
    return settings.get_kv(s, f"week_template:{ws.isoformat()}", None) or "normal"


def week_template(s: Session, ws: date | None) -> dict:
    return resolve(week_template_name(s, ws), settings.get(s, "week_templates"))


def suggested_template(s: Session, ws: date) -> str:
    lo, hi = day_start(ws), day_end(ws + timedelta(days=6))
    has_exam = s.scalars(select(Exam.id).where(Exam.status == "confirmed", Exam.date >= lo, Exam.date <= hi)).first()
    return suggest(has_exam is not None)


def crunch_for_days(s: Session, days: list[date]) -> tuple[set[int], dict[date, list[date]]]:
    """(ids of exams in crunch for these days, crunch days -> exam days). Empty if crunch is off."""
    if not settings.get(s, "crunch_enabled"):
        return set(), {}
    exams = {e.id: local_date(e.date) for e in s.scalars(select(Exam).where(Exam.status == "confirmed"))}
    return crunch.crunching_exams(exams, days), crunch.crunch_days(list(exams.values()), days)


def scheduler_config(s: Session, ws: date | None = None, now_dt: datetime | None = None) -> SchedulerConfig:
    """Caps/buffers from Settings, with the week's template applied (if ws is given), cut to the earned allowance."""
    caps = apply_caps(settings.get(s, "daily_cap_min"), week_template(s, ws))
    return earned.limit(s, SchedulerConfig(
        daily_cap_min={int(k): int(v) for k, v in caps.items()},
        buffer_between_min=int(settings.get(s, "buffer_between_min")),
        home_buffer_min=int(settings.get(s, "home_buffer_min")),
        commute_min=int(settings.get(s, "commute_min")),
        max_block_min=int(settings.get(s, "max_block_min")),
        min_chunk_min=int(settings.get(s, "min_chunk_min")),
        date_caps={d: int(settings.get(s, "travel_cap_min")) for d in travel_days(s)},
    ), ws, now_dt)


def travel_days(s: Session) -> set[date]:
    """Travel mode: trip days (Extras page) get a light plan and no gym."""
    return {date.fromisoformat(x) for x in settings.get(s, "travel_days")}


def event_kind(e: Event) -> str:
    if e.is_exam:
        return "exam"
    return "class" if e.source in ("ade", "demo") else "personal"


def fixed_events(s: Session, start: datetime, end: datetime, include_all_day: bool = False) -> list[Event]:
    q = select(Event).where(Event.status == "active", Event.start < end, Event.end > start)
    if not include_all_day:
        q = q.where(Event.all_day.is_(False), Event.is_fixed.is_(True))
    return list(s.scalars(q.order_by(Event.start)))


def routine_busy(s: Session, days: list[date]) -> list[Busy]:
    """Meals + the wind-down before bedtime (no study then)."""
    out = campus.wind_down(bedtimes(s, days), int(settings.get(s, "wind_down_min")))
    changed = day_meals(s)
    for meal in settings.get(s, "meals"):
        for d in days:
            if d.weekday() in meal.get("days", []):
                one_off = changed.get(d.isoformat(), {})
                times = one_off[meal["title"]] if meal["title"] in one_off else (meal["start"], meal["end"])
                if times:  # None = no such meal that day
                    out.append(Busy(local_dt(d, parse_hhmm(times[0])), local_dt(d, parse_hhmm(times[1])), "routine", meal["title"]))
    return out


# --- one-day changes: a class you skip, a meal at another time ---------------
def day_meals(s: Session) -> dict:
    """{"YYYY-MM-DD": {meal title: [start, end] | None}}"""
    return settings.get_kv(s, "day_meals", {}) or {}


def meals_on(s: Session, d: date) -> list[str]:
    return [m["title"] for m in settings.get(s, "meals") if d.weekday() in m.get("days", [])]


def set_day_meal(s: Session, d: date, title: str, start: str = "", end: str = "", mode: str = "move") -> tuple[str, str] | None:
    """mode 'move' (end defaults to the usual length) · 'skip' (no meal that day) · 'reset' (usual time)."""
    meal = next((m for m in settings.get(s, "meals") if m["title"].lower() == title.strip().lower()
                 and d.weekday() in m.get("days", [])), None)
    if meal is None:
        raise ValueError(f"No meal {title!r} on {fmt_day(d)}. That day: {', '.join(meals_on(s, d)) or 'none'}.")
    data = day_meals(s)
    day = dict(data.get(d.isoformat(), {}))
    times = None
    if mode == "reset":
        day.pop(meal["title"], None)
    elif mode == "skip":
        day[meal["title"]] = None
    else:
        try:
            a = local_dt(d, parse_hhmm(start))
            if end:
                z = local_dt(d, parse_hhmm(end))
            else:
                z = a + (local_dt(d, parse_hhmm(meal["end"])) - local_dt(d, parse_hhmm(meal["start"])))
        except ValueError as exc:
            raise ValueError("Use times like 11:00.") from exc
        if z <= a or local_date(z) != d:
            raise ValueError("The meal must end after it starts, on the same day.")
        times = (fmt_hhmm(to_local(a)), fmt_hhmm(to_local(z)))
        day[meal["title"]] = list(times)
    data = {**data, d.isoformat(): day}
    settings.set_kv(s, "day_meals", {k: v for k, v in data.items() if v})
    log(s, "day_meal", {"day": d.isoformat(), "meal": meal["title"], "mode": mode, "times": times})
    return times


def skip_event(s: Session, event_id: int) -> Event:
    """You won't be at this class / appointment: its time is free. Survives re-imports; restore_event undoes it."""
    e = s.get(Event, event_id)
    if e is None or e.status != "active":
        raise ValueError(f"No active event {event_id}.")
    if e.is_exam:
        raise ValueError("That's an exam: ignore it on the Exams page if it isn't yours.")
    e.status = "skipped"
    log(s, "skip_event", {"event_id": e.id, "title": e.title})
    return e


def restore_event(s: Session, event_id: int) -> Event:
    e = s.get(Event, event_id)
    if e is None or e.status != "skipped":
        raise ValueError(f"Event {event_id} isn't skipped.")
    e.status = "active"
    log(s, "restore_event", {"event_id": e.id, "title": e.title})
    return e


def skipped_events(s: Session, ws: date) -> list[Event]:
    lo, hi = day_start(ws), day_start(ws + timedelta(days=7))
    return list(s.scalars(select(Event).where(Event.status == "skipped", Event.start >= lo, Event.start < hi).order_by(Event.start)))


def protected_busy(s: Session, days: list[date]) -> list[Busy]:
    out = []
    for slot in s.scalars(select(RecurringSlot).where(RecurringSlot.kind == "protected", RecurringSlot.active.is_(True))):
        for d in days:
            if d.weekday() == slot.weekday:
                st = local_dt(d, parse_hhmm(slot.start_time))
                out.append(Busy(st, add_minutes(st, slot.duration_min), "protected", slot.title))
    return out


def course_session_busy(s: Session, days: list[date]) -> list[Busy]:
    out = []
    q = select(CourseSession).join(Course).where(Course.status == "active", Course.type == "fixed")
    for cs in s.scalars(q):
        for d in days:
            if d.weekday() != cs.weekday:
                continue
            if (cs.start_date and d < cs.start_date) or (cs.end_date and d > cs.end_date):
                continue
            st = local_dt(d, parse_hhmm(cs.start_time))
            out.append(Busy(st, add_minutes(st, cs.duration_min), "course", cs.course.name))
    return out


def all_busy(s: Session, days: list[date]) -> list[Busy]:
    """Everything fixed during these days: events, meals, protected time, fixed courses."""
    start, end = day_start(days[0]), day_end(days[-1])
    busy = [Busy(e.start, e.end, event_kind(e), e.title) for e in fixed_events(s, start, end)]
    return busy + routine_busy(s, days) + protected_busy(s, days) + course_session_busy(s, days)


def energy_windows(s: Session, days: list[date], ws: date | None = None) -> list[Window]:
    """Your energy windows (+ the extra windows of the week's template, e.g. holiday mornings)."""
    rows = [(w.weekday, w.start_time, w.end_time, w.level) for w in s.scalars(select(EnergyWindow))]
    rows += [(w["weekday"], w["start"], w["end"], w.get("level", "medium")) for w in week_template(s, ws).get("extra_windows", [])]
    out = []
    for d in days:
        for wd, a, z, level in rows:
            if wd == d.weekday():
                out.append(Window(local_dt(d, parse_hhmm(a)), local_dt(d, parse_hhmm(z)), level))
    return out


def campus_windows(s: Session, busy: list[Busy]) -> tuple[list[Window], list[Window]]:
    """(gap-finder windows between classes, library windows after early-finish days)."""
    gaps = campus.gap_windows(busy, int(settings.get(s, "gap_min_min")), int(settings.get(s, "buffer_between_min"))) \
        if settings.get(s, "gap_finder") else []
    lib = campus.library_windows(busy, parse_hhmm(settings.get(s, "library_until")),
                                 buffer_min=int(settings.get(s, "buffer_between_min"))) \
        if settings.get(s, "library_suggest") else []
    return gaps, lib


def gym_windows(s: Session, days: list[date]) -> list[Window]:
    out = []
    trips = travel_days(s)
    for w in settings.get(s, "gym_windows"):
        for d in days:
            if d.weekday() == w["weekday"] and d not in trips:
                out.append(Window(local_dt(d, parse_hhmm(w["start"])), local_dt(d, parse_hhmm(w["end"])), "gym"))
    return out


def first_class_start(s: Session, d: date) -> datetime | None:
    """Start of the first class / exam of day d (None if no class)."""
    for e in fixed_events(s, day_start(d), day_end(d)):
        if event_kind(e) in ("class", "exam"):
            return e.start
    return None


def bedtimes(s: Session, days: list[date]) -> dict[date, datetime]:
    """Bedtime per evening: your usual one, or earlier if tomorrow starts early (sleep backward)."""
    bt = settings.get(s, "bedtime")
    usual = {d: local_dt(d, parse_hhmm(settings.per_weekday(bt, d.weekday(), "23:00"))) for d in days}
    if not settings.get(s, "sleep_backward"):
        return usual
    commute, morning = int(settings.get(s, "commute_min")), int(settings.get(s, "morning_routine_min"))
    sleep_h = float(settings.get(s, "sleep_hours"))
    return {
        d: campus.sleep_backward_bedtime(u, first_class_start(s, d + timedelta(days=1)), commute, morning, sleep_h)
        for d, u in usual.items()
    }


@dataclass
class PlanContext:
    week_start: date
    days: list[date]
    start: datetime
    end: datetime
    horizon_start: datetime
    cfg: SchedulerConfig
    busy: list[Busy]
    windows: list[Window]
    crunch_ids: set[int] = field(default_factory=set)
    crunch_days: dict[date, list[date]] = field(default_factory=dict)
    template: str = "normal"


def build_context(s: Session, ws: date, now_dt: datetime | None = None, from_dt: datetime | None = None) -> PlanContext:
    days = week_days(ws)
    start, end = day_start(ws), day_end(days[-1])
    now_dt = now_dt or now()
    # New blocks start at least `lead_min` (15) from now (time to read the plan and get set up).
    hs = max(start, from_dt or add_minutes(now_dt, int(settings.get(s, "lead_min"))))
    busy = all_busy(s, days)
    cfg = scheduler_config(s, ws, now_dt)
    s.info["earned"] = (cfg.earned_min, end) if cfg.earned_min is not None else None  # read by earned.tune()
    gaps, lib = campus_windows(s, busy)
    cfg.stay_until = campus.stay_until(lib)  # library days: go home after the library hour
    crunch_ids, crunch_days = crunch_for_days(s, days)
    # task_score() reads this: revision for an exam in crunch gets ×2 (see engine/crunch.py)
    s.info["crunch_ids"] = crunch_ids
    from planner.services.goals import boosted_tags

    s.info["goal_tags"] = boosted_tags(s, max(ws, local_date(now_dt)))
    from planner.services.grades import subject_multipliers

    s.info["grade_mult"] = subject_multipliers(s)
    windows = energy_windows(s, days, ws) + gaps + lib
    return PlanContext(ws, days, start, end, hs, cfg, busy, windows, crunch_ids, crunch_days, week_template_name(s, ws))


# ---------------------------------------------------------------------------
# Task bookkeeping
# ---------------------------------------------------------------------------
def scheduled_minutes(task: Task) -> int:
    """Minutes of this task already sitting in the plan (not yet checked in)."""
    return sum(b.minutes for b in task.blocks if b.result is None and b.state in WORK_STATES)


def excluded_minutes(task: Task, ws: date) -> int:
    """Minutes you dropped (or a re-plan pushed out) THIS week -> not re-proposed this week."""
    lo, hi = day_start(ws), day_start(ws + timedelta(days=7))
    return sum(b.minutes for b in task.blocks if b.state in ("dropped", "removed") and b.result is None and lo <= b.start < hi)


def has_started(task: Task) -> bool:
    return any(b.result in ("done", "half") for b in task.blocks)


def estimate_ratios(s: Session) -> dict[str, float]:
    """Per-subject median actual/estimate from finished tasks (≥3 samples)."""
    samples: dict[str, list[tuple[int, int]]] = {}
    for t in s.scalars(select(Task).where(Task.status == "done", Task.category.notin_(["gym", "backlog"]))):
        actual = sum(b.actual_minutes or 0 for b in t.blocks)
        if t.est_minutes and actual:
            samples.setdefault(t.subject or "", []).append((t.est_minutes, actual))
    return {subj: correction_ratio(v) for subj, v in samples.items()}


def effective_remaining(task: Task, ratios: dict[str, float]) -> int:
    """Remaining minutes, corrected by your real speed in that subject if not started yet.
    Revision sessions, gym and backlog slots are time-boxed -> never corrected."""
    if task.category in ("gym", "backlog", "revision") or has_started(task):
        return task.remaining_minutes
    return corrected_minutes(task.remaining_minutes, ratios.get(task.subject or "", 1.0))


def schedulable_minutes(task: Task, ws: date, ratios: dict[str, float]) -> int:
    return max(effective_remaining(task, ratios) - scheduled_minutes(task) - excluded_minutes(task, ws), 0)


def scheduling_deadline(task: Task, s: Session, now_dt: datetime) -> datetime | None:
    """Deadline used for placing blocks (stricter than the real one)."""
    if task.source == "homework_time":
        return task.deadline  # its own day, never "finish a day early"
    if task.category == "revision" and task.exam_id:
        exam = s.get(Exam, task.exam_id)
        if exam:
            cut = day_start(local_date(exam.date))  # all revision done before exam day
            if is_weekly_revision(task) and task.deadline:
                return min(cut, task.deadline)  # weekend pieces: their own day; weekday piece: Friday night
            return cut
    if task.deadline is None:
        if task.week_start:
            return day_end(task.week_start + timedelta(days=6))
        return None
    n = int(settings.get(s, "homework_finish_days_before"))
    if task.category == "homework" and n > 0:
        cut = day_start(local_date(task.deadline) - timedelta(days=n - 1))
        if cut > add_minutes(now_dt, 60):
            return min(cut, task.deadline)
    return task.deadline


def task_score(task: Task, s: Session, now_dt: datetime) -> float:
    coef = None
    if task.exam_id:
        exam = s.get(Exam, task.exam_id)
        coef = exam.coefficient if exam else None
    base = score(
        task.base_priority,
        task.deadline,
        task.carry_count,
        now_dt,
        coefficient=coef,
        committed=task.committed,
        committed_boost=float(settings.get(s, "committed_boost")),
    )
    if task.category == "revision":
        base *= crunch.revision_multiplier(task.exam_id, s.info.get("crunch_ids", set()))
    if task.goal_tag and task.goal_tag in s.info.get("goal_tags", set()):
        base *= float(settings.get(s, "goal_behind_boost"))  # its monthly goal is behind this week (services/goals.py)
    base *= s.info.get("grade_mult", {}).get(task.subject, 1.0)  # weak / high-coefficient subject (services/grades.py)
    return round(base, 4)


def _slots(raw: list[dict]) -> list[WeeklySlot]:
    out = []
    for r in raw or []:
        try:
            out.append(WeeklySlot(int(r["weekday"]), parse_hhmm(r["start"]), parse_hhmm(r["end"])))
        except (KeyError, ValueError):
            continue
    return out


def task_item(task: Task, s: Session, minutes: int, now_dt: datetime) -> WorkItem:
    pref_slots: list[WeeklySlot] = []
    forbidden: list[WeeklySlot] = []
    max_block = min_chunk = None
    if task.course_id:
        course = s.get(Course, task.course_id)
        if course:
            pref_slots, forbidden = _slots(course.preferred_slots), _slots(course.forbidden_slots)
            max_block = course.max_session_min or None
            if task.module_id:  # a module is a unit: one block (unless longer than a max session)
                min_chunk = min(minutes, max_block or minutes)
    if task.source == "homework_time":  # one block on its day
        max_block = min_chunk = minutes
    rank, energy_days, exact = 5, False, task.exact_start if task.category == "backlog" else None
    if task.category == "revision" and is_weekly_revision(task):
        part = weekly_part(task)
        min_chunk = min(minutes, WEEKLY_MIN_BLOCK)
        if part == "wd":  # Mon–Fri only, best-energy days first, blocks of ~90 min
            max_block = max(int(settings.get(s, "revision_weekday_block_min")), WEEKLY_MIN_BLOCK)
            forbidden = forbidden + [WeeklySlot(wd, time(0, 0), time(23, 59)) for wd in (5, 6)]
            # IE #2 first: IE #1 also gets the whole weekend, so #2's weekday hours are the ones to protect
            rank, energy_days = (2 if (task.notes or "").startswith("IE #2") else 3), True
        elif part.endswith(":a"):  # weekend: the first block at 10:00 (else the nearest free spot that day)
            max_block, rank, exact = minutes, 3, task.exact_start
        else:  # weekend: the rest of the day's revision, after the other tasks
            max_block, rank = minutes, 9
    elif task.category == "revision":  # one session = one block, never split over two days
        max_block = max(int(settings.get(s, "revision_session_min")), 15)
        min_chunk = min(minutes, max_block)
    elif (task.category == "homework" and task.source != "homework_time" and task.deadline
          and task.deadline <= now_dt + timedelta(hours=48)):
        rank = 1  # due within 48 h: placed even before revision
    pref_date = task.preferred_date
    if pref_date and pref_date < local_date(now_dt):
        pref_date = local_date(now_dt)
    return earned.tune(s, task, WorkItem(
        key=f"task:{task.id}",
        title=task.title,
        minutes=minutes,
        score=task_score(task, s, now_dt),
        task_id=task.id,
        kind=task.category,
        subject=task.subject,
        deadline=scheduling_deadline(task, s, now_dt),
        earliest=task.not_before,
        preferred_date=pref_date,
        exact_start=exact,
        preferred_slots=pref_slots,
        forbidden_slots=forbidden,
        max_block=max_block,
        min_chunk=min_chunk,
        counts_toward_cap=task.category != "gym",
        tiny_step=task.tiny_step or default_tiny_step(task.category, task.title),
        rank=rank,
        energy_days=energy_days,
    ))


def block_to_placed(b: Block, s: Session, now_dt: datetime) -> PlacedBlock:
    t = b.task
    return PlacedBlock(
        key=f"task:{t.id}",
        title=b.title or t.title,
        start=b.start,
        end=b.end,
        task_id=t.id,
        kind=b.kind,
        score=task_score(t, s, now_dt),
        tiny_step=b.tiny_step,
        energy=b.energy,
        subject=t.subject,
        block_id=b.id,
        locked=b.pinned,
        deadline=scheduling_deadline(t, s, now_dt),
        counts_toward_cap=b.kind != "gym",
    )


def plannable_tasks(s: Session, ws: date, now_dt: datetime | None = None) -> list[Task]:
    """Open tasks that may get blocks in week `ws` (gym excluded: planned separately)."""
    week_end = ws + timedelta(days=6)
    crunch_ids, crunch_days = crunch_for_days(s, week_days(ws))
    out = []
    for t in s.scalars(select(Task).where(Task.status == "open", Task.needs_decision.is_(False))):
        if t.category == "gym":
            continue
        if t.source == "homework_time" and t.deadline and t.deadline <= (now_dt or now()):
            continue
        if t.not_before and t.not_before > day_end(week_end):
            continue
        # exam crunch: backlog slots on crunch days wait, low-priority courses pause
        if t.category == "backlog" and t.exact_start and local_date(t.exact_start) in crunch_days:
            continue
        if t.week_start and t.week_start != ws:
            continue
        if t.category == "revision" and t.preferred_date and t.preferred_date > week_end + timedelta(days=1):
            continue
        if t.course_id:
            c = s.get(Course, t.course_id)
            if c is None or c.status != "active" or crunch.pauses_course(c.priority, bool(crunch_ids)):
                continue
        out.append(t)
    return out


# ---------------------------------------------------------------------------
# Turning exams / courses / gym / backlog slots into tasks
# ---------------------------------------------------------------------------
def close_past_weekly_tasks(s: Session, current_ws: date, now_dt: datetime) -> int:
    """Gym & backlog tasks of past weeks -> 'missed' (weekly targets: no snowball).
    Revision tasks of past exams -> 'missed'."""
    n = 0
    for t in s.scalars(select(Task).where(Task.status == "open", Task.week_start.is_not(None), Task.week_start < current_ws)):
        t.status = "missed"
        n += 1
    for t in s.scalars(select(Task).where(Task.status == "open", Task.source == "homework_time", Task.deadline <= now_dt)):
        t.status = "missed" if t.blocks else "dropped"  # that day is over
        n += 1
    for t in s.scalars(select(Task).where(Task.status == "open", Task.category == "revision", Task.exam_id.is_not(None))):
        exam = s.get(Exam, t.exam_id)
        if exam is None or exam.date <= now_dt or exam.status != "confirmed":
            t.status = "missed" if exam and exam.date <= now_dt else "dropped"
            n += 1
    return n


def sync_revision_tasks(s: Session, today: date, now_dt: datetime) -> None:
    session_min = int(settings.get(s, "revision_session_min"))
    gap = float(settings.get(s, "revision_gap_fraction"))
    last_before = int(settings.get(s, "revision_last_days_before"))
    horizon = int(settings.get(s, "revision_horizon_days"))
    weak_factor = float(settings.get(s, "weak_topic_gap_factor"))
    priority = int(settings.get(s, "auto_task_priority"))
    for exam in s.scalars(select(Exam).where(Exam.status == "confirmed", Exam.date > now_dt)):
        exam_day = local_date(exam.date)
        for topic in exam.topics:
            if not topic.ready:  # waiting for your keep / rename / reject + confidence
                continue
            n_total = sessions_for_confidence(topic.confidence)
            topic.sessions_planned = n_total
            n_remaining = max(n_total - topic.sessions_done, 0)
            # weak topics (confidence 1–2): sessions closer together
            topic_gap = gap * weak_factor if topic.confidence <= 2 else gap
            dates = revision_dates(today, exam_day, n_remaining, topic_gap, last_before, horizon)
            tasks = list(s.scalars(select(Task).where(Task.topic_id == topic.id).order_by(Task.id)))
            open_tasks = [t for t in tasks if t.status == "open"]
            for t in open_tasks[len(dates):]:  # fewer sessions needed now (e.g. confidence went up)
                t.status = "dropped"
            open_tasks = open_tasks[: len(dates)]
            while len(open_tasks) < len(dates):
                k = len(tasks) + 1
                t = Task(
                    title="",
                    category="revision",
                    subject=exam.subject,
                    base_priority=priority,
                    est_minutes=session_min,
                    remaining_minutes=session_min,
                    source="exam",
                    source_ref=f"topic:{topic.id}:{k}",
                    exam_id=exam.id,
                    topic_id=topic.id,
                )
                s.add(t)
                tasks.append(t)
                open_tasks.append(t)
            for i, (t, d) in enumerate(zip(open_tasks, dates)):
                k = topic.sessions_done + i + 1
                desc, tiny = session_plan(topic.name, k, n_total)
                t.title = f"Révision {exam.subject} — {topic.name} ({k}/{n_total})"
                t.preferred_date = d
                t.deadline = exam.date
                t.notes = desc
                if not t.tiny_step or t.tiny_step.startswith(("Open a blank", "Open the TD", "Find one past")):
                    t.tiny_step = tiny


def sync_general_revision_tasks(s: Session, today: date, now_dt: datetime) -> None:
    """Exams with no approved topic yet still get revision: general sessions on the subject
    (4 for a coefficient >= 2, else 3), spaced like topic sessions. Once a topic is ready
    (kept + rated), the open general sessions are dropped and per-topic sessions take over."""
    session_min = int(settings.get(s, "revision_session_min"))
    gap = float(settings.get(s, "revision_gap_fraction"))
    last_before = int(settings.get(s, "revision_last_days_before"))
    horizon = int(settings.get(s, "revision_horizon_days"))
    priority = int(settings.get(s, "auto_task_priority"))
    n_sessions = settings.get(s, "general_revision_sessions")
    for exam in s.scalars(select(Exam).where(Exam.status == "confirmed", Exam.date > now_dt)):
        tasks = list(s.scalars(select(Task).where(Task.source_ref.like(f"general:{exam.id}:%")).order_by(Task.id)))
        open_tasks = [t for t in tasks if t.status == "open"]
        if any(tp.ready for tp in exam.topics):
            for t in open_tasks:
                t.status = "dropped"
            continue
        n_total = int(n_sessions["coef_2_plus"] if (exam.coefficient or 1) >= 2 else n_sessions["other"])
        n_done = sum(1 for t in tasks if t.status == "done")
        dates = revision_dates(today, local_date(exam.date), max(n_total - n_done, 0), gap, last_before, horizon)
        for t in open_tasks[len(dates):]:
            t.status = "dropped"
        open_tasks = open_tasks[: len(dates)]
        while len(open_tasks) < len(dates):
            t = Task(title="", category="revision", subject=exam.subject, base_priority=priority, est_minutes=session_min,
                     remaining_minutes=session_min, source="exam", source_ref=f"general:{exam.id}:{len(tasks) + 1}",
                     exam_id=exam.id)
            s.add(t)
            tasks.append(t)
            open_tasks.append(t)
        for i, (t, d) in enumerate(zip(open_tasks, dates)):
            k = n_done + i + 1
            desc, tiny = session_plan(exam.subject, k, n_total)
            t.title = f"Révision {exam.subject} — general ({k}/{n_total})"
            t.preferred_date, t.deadline = d, exam.date
            t.notes = desc + " No topics yet: start with the chapter you fear most (add topics on the Exams page)."
            if not t.tiny_step:
                t.tiny_step = tiny


# ---------------------------------------------------------------------------
# Weekly revision (default mode): each week revises for the next two IEs
# ---------------------------------------------------------------------------
WEEKLY_MIN_BLOCK = 60  # revision blocks are at least 1 h
OLD_REVISION_REFS = ("topic:", "general:", "interleave:")


def is_weekly_revision(task: Task) -> bool:
    return (task.source_ref or "").startswith("weekly:")


def weekly_part(task: Task) -> str:
    """'wd' (Mon–Fri budget) or 'we:YYYY-MM-DD:a|b' (weekend first block / the rest)."""
    return (task.source_ref or "").split(":", 3)[3] if is_weekly_revision(task) else ""


def weekly_ies(s: Session, ws: date) -> list[Exam]:
    """IE #1 and #2 for week ws: the first two confirmed exams after that week's Sunday,
    each within `revision_ie_horizon_days` of that Sunday."""
    sunday = ws + timedelta(days=6)
    horizon = int(settings.get(s, "revision_ie_horizon_days"))
    q = select(Exam).where(Exam.status == "confirmed", Exam.date >= day_start(sunday + timedelta(days=1)))
    exams = [e for e in s.scalars(q.order_by(Exam.date, Exam.id)) if (local_date(e.date) - sunday).days <= horizon]
    return exams[:2]


def _revision_label(exam: Exam) -> str:
    ready = sorted((t for t in exam.topics if t.ready), key=lambda t: (t.confidence, t.id))
    return ", ".join(t.name for t in ready[:3]) if ready else "general"


def sync_weekly_revision(s: Session, ws: date, now_dt: datetime) -> None:
    """Revision tasks of week ws (weekly mode):
    IE #1: `revision_near_weekday_min` on Mon–Fri + `revision_weekend_day_min` on Saturday and on Sunday
           (a first block of `revision_weekend_first_min` at `revision_weekend_start`, the rest after other tasks);
    IE #2: `revision_next_weekday_min` on Mon–Fri.
    Tasks belong to their week (closed after it, no snowball). Tasks that already have blocks are never changed."""
    today = local_date(now_dt)
    priority = int(settings.get(s, "auto_task_priority"))
    first_min = int(settings.get(s, "revision_weekend_first_min"))
    day_min = int(settings.get(s, "revision_weekend_day_min"))
    start_at = parse_hhmm(settings.get(s, "revision_weekend_start"))
    friday_end = day_end(ws + timedelta(days=4))
    wanted: dict[str, tuple[Exam, int, dict]] = {}
    for rank, exam in enumerate(weekly_ies(s, ws), 1):
        wd_min = int(settings.get(s, "revision_near_weekday_min" if rank == 1 else "revision_next_weekday_min"))
        if wd_min > 0 and today <= ws + timedelta(days=4):
            wanted[f"weekly:{exam.id}:{ws.isoformat()}:wd"] = (exam, wd_min, dict(
                not_before=day_start(ws), deadline=min(exam.date, friday_end), preferred_date=None, exact_start=None,
                kind="weekdays", rank=rank))
        if rank != 1 or day_min <= 0:
            continue
        for d in (ws + timedelta(days=5), ws + timedelta(days=6)):
            if d < today:
                continue
            a, b = min(first_min, day_min), max(day_min - first_min, 0)
            common = dict(not_before=day_start(d), deadline=day_end(d), preferred_date=d, rank=rank)
            wanted[f"weekly:{exam.id}:{ws.isoformat()}:we:{d.isoformat()}:a"] = (
                exam, a, {**common, "exact_start": local_dt(d, start_at), "kind": f"{fmt_day(d)} morning"})
            if b:
                wanted[f"weekly:{exam.id}:{ws.isoformat()}:we:{d.isoformat()}:b"] = (
                    exam, b, {**common, "exact_start": None, "kind": f"{fmt_day(d)}, after the rest"})

    existing = {t.source_ref: t for t in s.scalars(
        select(Task).where(Task.source_ref.like(f"weekly:%:{ws.isoformat()}:%")))}
    wanted, no_room = earned.fit_revision(s, ws, wanted, existing, now_dt)
    for ref, t in existing.items():
        if ref not in wanted and t.status == "open":
            # not one of this week's two IEs anymore (or the budget went to 0)
            if drop_task_unless_committed(s, t) and ref in no_room:
                t.notes = earned.PAUSED
        elif ref in wanted and t.status == "dropped" and t.notes == earned.PAUSED:
            t.status = "open"  # there is room again
    for ref, (exam, minutes, f) in wanted.items():
        t = existing.get(ref)
        if t is None:
            t = Task(title="", category="revision", source="exam", source_ref=ref, exam_id=exam.id, week_start=ws,
                     base_priority=priority, est_minutes=minutes, remaining_minutes=minutes)
            s.add(t)
        elif has_committed_blocks(t) or t.status != "open":
            continue  # already approved / checked in, done, or dropped by you: leave it
        t.subject = exam.subject
        t.est_minutes = t.remaining_minutes = minutes
        t.not_before, t.deadline = f["not_before"], f["deadline"]
        t.preferred_date, t.exact_start = f["preferred_date"], f["exact_start"]
        t.title = f"Révision {exam.subject} — {_revision_label(exam)}"
        t.notes = (f"IE #{f['rank']} {fmt_day(local_date(exam.date))}: {fmt_minutes(minutes)} ({f['kind']}). "
                   "Retrieval first: closed book, past IE / TD exercises, then check and redo what failed.")
        if not t.tiny_step:
            t.tiny_step = "Open the last TD / past IE and start exercise 1 closed book (2 min)."


def weekend_revision_reserved(s: Session, ws: date, ratios: dict[str, float]) -> list[PlacedBlock]:
    """Placeholders for the weekend revision blocks at their exact time (so gym doesn't take that morning)."""
    out = []
    for t in s.scalars(select(Task).where(Task.status == "open", Task.source_ref.like(f"weekly:%:{ws.isoformat()}:we:%:a"))):
        m = schedulable_minutes(t, ws, ratios)
        if t.exact_start and m > 0:
            out.append(PlacedBlock(key=f"task:{t.id}", title=t.title, start=t.exact_start,
                                   end=add_minutes(t.exact_start, m), task_id=t.id, kind="revision",
                                   counts_toward_cap=False))
    return out


def has_committed_blocks(task: Task) -> bool:
    """Approved, accepted (locked) or checked-in blocks: things you said yes to. Plain proposals don't count."""
    return any(b.state == "approved" or b.locked or b.result for b in task.blocks)


def drop_task_unless_committed(s: Session, task: Task) -> bool:
    if has_committed_blocks(task):
        return False
    for b in list(task.blocks):
        if b.state == "proposed":
            s.delete(b)
    task.status = "dropped"
    return True


def drop_open_revision(s: Session, prefixes: tuple[str, ...]) -> None:
    """Switching revision mode: open tasks of the other mode are dropped (with their plain proposals),
    unless you already approved, accepted or checked in one of their blocks."""
    for t in s.scalars(select(Task).where(Task.status == "open", Task.category == "revision")):
        if (t.source_ref or "").startswith(prefixes):
            drop_task_unless_committed(s, t)


def sync_homework_time(s: Session, ws: date, now_dt: datetime | None = None) -> None:
    """One "Homework time" block on each chosen day (default Mon–Fri); the planner picks the time."""
    minutes = int(settings.get(s, "homework_time_min"))
    days = {int(d) for d in settings.get(s, "homework_time_days")}
    for d in week_days(ws):
        ref = f"hwtime:{d.isoformat()}"
        t = s.scalars(select(Task).where(Task.source_ref == ref)).first()
        if minutes <= 0 or d.weekday() not in days:
            if t and t.status == "open" and not t.blocks:
                t.status = "dropped"
            continue
        if t is None:
            s.add(Task(title="Homework time", category="homework", base_priority=int(settings.get(s, "auto_task_priority")),
                       est_minutes=minutes,
                       remaining_minutes=minutes, week_start=ws, preferred_date=d, not_before=day_start(d),
                       deadline=day_end(d), source="homework_time", source_ref=ref,
                       tiny_step="Open your agenda and start the exercise due first (1 min)."))
        elif t.status == "dropped" and not t.blocks and t.deadline > (now_dt or now()):
            t.status = "open"  # switched back on
        if t is not None and t.status == "open" and not t.blocks and t.est_minutes != minutes:
            t.est_minutes = t.remaining_minutes = minutes


def sync_interleaved_tasks(s: Session, today: date, now_dt: datetime) -> None:
    """Weekend session mixing problems from all topics of an exam (interleaving).

    One per Saturday between today and the exam, within the revision horizon,
    for exams with at least 2 topics. Mixing topics is harder in the moment but
    sticks much better than one topic at a time."""
    if not settings.get(s, "interleave"):
        return
    session_min = int(settings.get(s, "revision_session_min"))
    horizon = int(settings.get(s, "revision_horizon_days"))
    for exam in s.scalars(select(Exam).where(Exam.status == "confirmed", Exam.date > now_dt)):
        ready = [t for t in exam.topics if t.ready]
        if len(ready) < 2:
            continue
        exam_day = local_date(exam.date)
        d = today + timedelta(days=(5 - today.weekday()) % 7)  # next Saturday (or today)
        while d < exam_day and (exam_day - d).days <= horizon:
            ref = f"interleave:{exam.id}:{d.isoformat()}"
            if not s.scalars(select(Task.id).where(Task.source_ref == ref)).first():
                names = ", ".join(t.name for t in ready[:4])
                s.add(Task(
                    title=f"Révision {exam.subject} — mixed problems ({names})",
                    category="revision", subject=exam.subject, base_priority=int(settings.get(s, "auto_task_priority")),
                    est_minutes=session_min, remaining_minutes=session_min, source="exam", source_ref=ref,
                    exam_id=exam.id, preferred_date=d, deadline=exam.date,
                    tiny_step="Pick one exercise per topic, shuffle them, start with the one you fear most (2 min).",
                    notes="Interleaved practice: switch topic every exercise, closed book first.",
                ))
            d += timedelta(days=7)


def sync_gym_tasks(s: Session, ws: date) -> None:
    if not settings.get(s, "gym_enabled"):
        return
    target = int(week_template(s, ws).get("gym_target", settings.get(s, "gym_target_per_week")))
    minutes = int(settings.get(s, "gym_minutes"))
    existing = list(s.scalars(select(Task).where(Task.category == "gym", Task.week_start == ws)))
    for k in range(len(existing) + 1, target + 1):
        s.add(
            Task(
                title=f"Gym ({k}/{target})",
                category="gym",
                est_minutes=minutes,
                remaining_minutes=minutes,
                week_start=ws,
                source="gym",
                source_ref=f"gym:{ws.isoformat()}:{k}",
                tiny_step=default_tiny_step("gym"),
            )
        )


def sync_backlog_tasks(s: Session, ws: date) -> None:
    if not week_template(s, ws).get("backlog", True):
        return  # e.g. exam week template: no backlog slots
    for slot in s.scalars(select(RecurringSlot).where(RecurringSlot.kind == "backlog", RecurringSlot.active.is_(True))):
        ref = f"backlog:{slot.id}:{ws.isoformat()}"
        if s.scalars(select(Task).where(Task.source_ref == ref)).first():
            continue
        d = ws + timedelta(days=slot.weekday)
        s.add(
            Task(
                title=slot.title,
                category="backlog",
                est_minutes=slot.duration_min,
                remaining_minutes=slot.duration_min,
                week_start=ws,
                exact_start=local_dt(d, parse_hhmm(slot.start_time)),
                source="backlog",
                source_ref=ref,
                tiny_step=slot.tiny_step or default_tiny_step("backlog"),
            )
        )


def sync_all(s: Session, ws: date, now_dt: datetime) -> None:
    t = local_date(now_dt)
    close_past_weekly_tasks(s, week_start_of(t), now_dt)
    if settings.get(s, "revision_mode") == "weekly":
        drop_open_revision(s, OLD_REVISION_REFS)
        sync_weekly_revision(s, ws, now_dt)
    else:
        drop_open_revision(s, ("weekly:",))
        sync_revision_tasks(s, t, now_dt)
        sync_general_revision_tasks(s, t, now_dt)
        sync_interleaved_tasks(s, t, now_dt)
    from planner.services.courses import sync_courses  # courses v2 (ordering, max active, prep/after…)

    sync_courses(s, ws, now_dt)
    sync_gym_tasks(s, ws)
    sync_backlog_tasks(s, ws)
    sync_homework_time(s, ws, now_dt)
    s.flush()


# ---------------------------------------------------------------------------
# Proposal
# ---------------------------------------------------------------------------
def week_blocks(s: Session, ws: date, states: tuple[str, ...] = WORK_STATES) -> list[Block]:
    lo, hi = day_start(ws), day_start(ws + timedelta(days=7))
    q = select(Block).where(Block.start >= lo, Block.start < hi, Block.state.in_(states)).order_by(Block.start)
    return list(s.scalars(q))


@dataclass
class ProposalSummary:
    week_start: date
    created: int
    result: ScheduleResult
    gym_unplaced: list[Unplaced] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _new_block(p: PlacedBlock, state: str = "proposed") -> Block:
    return Block(
        task_id=p.task_id,
        start=p.start,
        end=p.end,
        state=state,
        kind=p.kind,
        title=p.title,
        tiny_step=p.tiny_step,
        energy=p.energy,
        score=p.score,
    )


def generate_proposal(
    s: Session, ws: date, now_dt: datetime | None = None, from_dt: datetime | None = None
) -> ProposalSummary:
    """(Re)generate the proposed blocks of week `ws`. Approved and accepted blocks are kept."""
    now_dt = now_dt or now()
    sync_all(s, ws, now_dt)
    ctx = build_context(s, ws, now_dt, from_dt)

    for b in week_blocks(s, ws, ("proposed",)):
        if not b.locked or b.end <= ctx.horizon_start:
            s.delete(b)
    s.flush()
    s.expire_all()

    existing = week_blocks(s, ws)
    committed = [block_to_placed(b, s, now_dt) for b in existing]
    ratios = estimate_ratios(s)

    # Weekend revision mornings (weekly mode) are kept free for revision: gym plans around them.
    revision_mornings = weekend_revision_reserved(s, ws, ratios)
    # --- gym first (it has its own windows & rules) ------------------------
    gym_blocks: list[PlacedBlock] = []
    gym_unplaced: list[Unplaced] = []
    if settings.get(s, "gym_enabled"):
        gym_tasks = [
            t
            for t in s.scalars(select(Task).where(Task.category == "gym", Task.week_start == ws, Task.status == "open"))
            if scheduled_minutes(t) == 0 and excluded_minutes(t, ws) == 0
        ]
        done_days = {local_date(b.start) for b in existing if b.kind == "gym"}
        done_days |= {
            local_date(b.start)
            for t in s.scalars(select(Task).where(Task.category == "gym", Task.week_start == ws))
            for b in t.blocks
            if b.result in ("done", "half")
        }
        class_min: dict[date, int] = {}
        for b in ctx.busy:
            if b.kind in ("class", "exam"):
                d = local_date(b.start)
                class_min[d] = class_min.get(d, 0) + int((b.end - b.start).total_seconds() // 60)
        exam_days = {local_date(b.start) for b in ctx.busy if b.kind == "exam"}
        exam_days |= {local_date(e.date) for e in s.scalars(select(Exam).where(Exam.status == "confirmed"))}
        gym_blocks, gym_unplaced = plan_gym(
            [task_item(t, s, t.remaining_minutes, now_dt) for t in gym_tasks],
            ctx.days,
            gym_windows(s, ctx.days),
            ctx.busy,
            committed + revision_mornings,
            ctx.cfg,
            bedtimes(s, ctx.days),
            float(settings.get(s, "gym_bedtime_gap_h")),
            class_min,
            exam_days,
            int(settings.get(s, "gym_min_days_between")),
            done_days,
            ctx.horizon_start,
        )
        name_gym_splits(s, ws, gym_blocks)

    # --- everything else ----------------------------------------------------
    items = []
    for t in plannable_tasks(s, ws, now_dt):
        m = schedulable_minutes(t, ws, ratios)
        if m > 0:
            items.append(task_item(t, s, m, now_dt))
    windows = list(ctx.windows)
    if settings.get(s, "study_after_gym"):
        windows += campus.after_gym_windows(gym_blocks, buffer_min=ctx.cfg.buffer_between_min)
    small = ctx.cfg.earned_min is not None  # the order of the work matters then: greedy follows it, CP-SAT doesn't
    if settings.get(s, "solver") == "cpsat" and not small:
        from planner.engine.scheduler_cpsat import schedule_cpsat

        res = schedule_cpsat(items, windows, ctx.busy, ctx.cfg, committed + gym_blocks, ctx.days, ctx.horizon_start,
                             ctx.end, late_after=parse_hhmm(settings.get(s, "late_after")))
    else:
        res = schedule(items, windows, ctx.busy, ctx.cfg, committed + gym_blocks, ctx.days, ctx.horizon_start, ctx.end)

    for p in gym_blocks + res.blocks:
        s.add(_new_block(p))

    warnings = left_out(items, res.unplaced) if small else list(res.warnings)
    if ctx.crunch_ids:
        names = [e.title for e in s.scalars(select(Exam).where(Exam.id.in_(ctx.crunch_ids)))]
        warnings.insert(0, f"🔥 Exam crunch ({', '.join(names)}): revision first, backlog slots on crunch days "
                           "and low-priority courses are paused this week.")
    if gym_unplaced:
        target = int(settings.get(s, "gym_target_per_week"))
        warnings.append(f"Gym: {len(gym_unplaced)} of {target} session(s) don't fit this week (check gym windows / bedtime).")
    n_dec = len(list(s.scalars(select(Task.id).where(Task.status == "open", Task.needs_decision.is_(True)))))
    if n_dec:
        warnings.append(f"{n_dec} task(s) carried 3 times — decide on the Check-in page (split / shrink / pin / drop).")
    settings.set_kv(s, f"warnings:{ws.isoformat()}", warnings)
    log(s, "generate_proposal", {"week": ws.isoformat(), "blocks": len(gym_blocks) + len(res.blocks)})
    s.flush()
    return ProposalSummary(ws, len(gym_blocks) + len(res.blocks), res, gym_unplaced, warnings)


# ---------------------------------------------------------------------------
# Gym splits, "never miss twice"
# ---------------------------------------------------------------------------
def long_tp_days(s: Session, days: list[date], min_minutes: int | None = None) -> set[date]:
    """Days with a long standing TP (practical) -> no legs that day or the day before."""
    min_minutes = int(settings.get(s, "long_tp_min")) if min_minutes is None else min_minutes
    out = set()
    lo, hi = day_start(days[0]), day_end(days[-1] + timedelta(days=1))
    for e in fixed_events(s, lo, hi):
        if e.kind == "TP" and (e.end - e.start).total_seconds() >= min_minutes * 60:
            out.add(local_date(e.start))
    return out


def name_gym_splits(s: Session, ws: date, gym_blocks: list[PlacedBlock]) -> None:
    """Label this week's new gym blocks Push / Pull / Legs, continuing the rotation."""
    splits = settings.get(s, "gym_splits") or []
    if not splits or not gym_blocks:
        return
    done_before = sum(
        1 for b in s.scalars(select(Block).where(Block.kind == "gym", Block.start < day_start(ws)))
        if b.result in ("done", "half")
    )
    done_this_week = [b for b in week_blocks(s, ws) if b.kind == "gym" and b.result in ("done", "half")]
    start_index = done_before + len(done_this_week)
    days = sorted(local_date(g.start) for g in gym_blocks)
    labels = assign_splits(days, splits, start_index, long_tp_days(s, days))
    for g in gym_blocks:
        split = labels.get(local_date(g.start))
        if split:
            g.title = f"Gym — {split}"


def never_miss_twice_for(s: Session, b: Block) -> bool:
    """Was the previous session of this weekly habit (gym, or the same backlog slot) skipped?"""
    t = b.task
    if t is None or t.category not in ("gym", "backlog"):
        return False
    q = select(Block).join(Task).where(Block.start < b.start, Block.state == "approved")
    if t.category == "gym":
        q = q.where(Block.kind == "gym")
    else:
        slot_prefix = ":".join(t.source_ref.split(":")[:2])  # backlog:<slot id>
        q = q.where(Task.source_ref.like(f"{slot_prefix}:%"))
    prev = list(s.scalars(q.order_by(Block.start.desc()).limit(3)))
    return never_miss_twice([x.result for x in reversed(prev)])


def snapshot_week(s: Session, ws: date, reason: str) -> PlanVersion:
    """Save the current approved plan of week ws (plan history / undo)."""
    snap = [
        {"block_id": b.id, "task_id": b.task_id, "title": b.title, "start": b.start.isoformat(),
         "end": b.end.isoformat(), "kind": b.kind, "result": b.result}
        for b in week_blocks(s, ws, ("approved",))
    ]
    v = PlanVersion(week_start=ws, snapshot_json=snap, reason=reason)
    s.add(v)
    s.flush()
    return v


def approve_week(s: Session, ws: date) -> int:
    """Approve every proposed block of the week + save a snapshot (plan history)."""
    proposed = week_blocks(s, ws, ("proposed",))
    for b in proposed:
        b.state = "approved"
    s.flush()
    snapshot_week(s, ws, "approve")
    log(s, "approve_week", {"week": ws.isoformat(), "approved": [b.id for b in proposed]})
    return len(proposed)


def accept_block(s: Session, block_id: int) -> None:
    b = s.get(Block, block_id)
    if b and b.state == "proposed":
        b.locked = True


def validate_slot(s: Session, start: datetime, end: datetime, ignore_block_id: int | None = None) -> list[str]:
    """Reasons why [start, end) can't be used (empty list = OK)."""
    errors = []
    if end <= start:
        return ["End must be after start."]
    d0, d1 = local_date(start), local_date(end)
    days = [d0 + timedelta(days=i) for i in range((d1 - d0).days + 1)]
    for b in all_busy(s, days):
        if b.kind == "routine":
            continue
        if start < b.end and b.start < end:
            errors.append(f"Overlaps a fixed event: {b.label}")
    for blk in s.scalars(select(Block).where(Block.state.in_(WORK_STATES), Block.start < end, Block.end > start)):
        if blk.id != ignore_block_id:
            errors.append(f"Overlaps another block: {blk.title}")
    return errors


def allowed_hours(s: Session, d: date) -> tuple[datetime, datetime]:
    """When manual blocks may sit on day d: from wake-up to your usual bedtime."""
    wake = local_dt(d, parse_hhmm(settings.get(s, "wake_time")))
    bt = parse_hhmm(settings.per_weekday(settings.get(s, "bedtime"), d.weekday(), "23:00"))
    bed = local_dt(d + timedelta(days=1) if bt <= parse_hhmm(settings.get(s, "wake_time")) else d, bt)
    return wake, bed


def check_placement(s: Session, start: datetime, minutes: int, ignore_block_id: int | None = None) -> list[str]:
    """The ONE validator for every manual placement (move, drag, quick-add, assistant).

    Reasons why a block of `minutes` at `start` can't go there (empty list = OK):
    5-minute grid, inside allowed hours, no overlap with fixed events or other blocks.
    No buffer here: the planner leaves gaps between blocks, but you may fill them by hand.
    Meals are routines: a manual block may use them."""
    gran = 5
    if minutes <= 0:
        return ["The block needs a duration."]
    loc = to_local_dt(start)
    if loc.minute % gran or loc.second or minutes % gran:
        return ["Use the 5-minute grid (e.g. 19:35 for 45 min)."]
    end = add_minutes(start, minutes)
    wake, bed = allowed_hours(s, loc.date())
    if start < wake or end > bed:
        return [f"Outside your allowed hours ({fmt_hhmm(wake)}–{fmt_hhmm(bed)})."]
    errors = []
    d0 = loc.date()
    for b in all_busy(s, [d0 - timedelta(days=1), d0, d0 + timedelta(days=1)]):
        if b.kind != "routine" and start < b.end and b.start < end:
            errors.append(f"Overlaps a fixed event: {b.label}")
    for blk in s.scalars(select(Block).where(Block.state.in_(WORK_STATES), Block.start < end, Block.end > start)):
        if blk.id != ignore_block_id:
            errors.append(f"Overlaps another block: {blk.title}")
    return errors


def move_block(s: Session, block_id: int, new_start: datetime, minutes: int, validate: bool = True) -> list[str]:
    """Move a block (proposed or approved). Returns errors; empty = moved.
    validate=False only for undo (putting a block back where it was)."""
    b = s.get(Block, block_id)
    if b is None:
        return ["Block not found."]
    new_end = add_minutes(new_start, minutes)
    errors = check_placement(s, new_start, minutes, ignore_block_id=block_id) if validate else []
    if errors:
        return errors
    old = (b.start.isoformat(), b.end.isoformat())
    b.start, b.end, b.locked, b.pinned = new_start, new_end, True, True
    b.energy = "pinned"
    log(s, "move_block", {"block_id": b.id, "old": old, "new": (new_start.isoformat(), new_end.isoformat())})
    return []


def drop_block(s: Session, block_id: int) -> None:
    """Remove a block from the plan. The task stays open (it'll come back next week)."""
    b = s.get(Block, block_id)
    if b and b.state in WORK_STATES and b.result is None:
        prev = b.state
        b.state = "dropped"
        log(s, "drop_block", {"block_id": b.id, "previous_state": prev})


def add_fixed_event(s: Session, title: str, start: datetime, end: datetime, location: str = "") -> Event:
    """One-off protected personal time / fixed event you add by hand (never moved)."""
    ev = Event(
        source="manual",
        uid=f"manual-{start.isoformat()}-{title[:40]}",
        title=title,
        kind="personal",
        start=start,
        end=end,
        location=location,
        is_fixed=True,
    )
    s.add(ev)
    log(s, "add_fixed_event", {"title": title, "start": start.isoformat()})
    return ev


# ---------------------------------------------------------------------------
# Capacity & export
# ---------------------------------------------------------------------------
@dataclass
class Capacity:
    per_day: dict[date, tuple[int, int]]  # day -> (planned minutes, cap)

    @property
    def used(self) -> int:
        return sum(u for u, _ in self.per_day.values())

    @property
    def cap(self) -> int:
        return sum(c for _, c in self.per_day.values())

    def label(self) -> str:
        return f"{self.used / 60:.1f} / {self.cap / 60:.1f} h used"


def capacity(s: Session, ws: date) -> Capacity:
    cfg = scheduler_config(s, ws)
    per = {d: [0, cfg.cap_for(d)] for d in week_days(ws)}
    for b in week_blocks(s, ws):
        if b.kind != "gym":
            d = local_date(b.start)
            if d in per:
                per[d][0] += b.minutes
    return Capacity({d: (u, c) for d, (u, c) in per.items()})


def active_if_then(s: Session, ws: date) -> list[IfThen]:
    q = select(IfThen).where(IfThen.active.is_(True))
    return [i for i in s.scalars(q) if i.week_start in (None, ws)]


def export_week_ics(s: Session, ws: date) -> tuple[bytes, str]:
    """Write approved blocks of the week to exports/plannner_<week>.ics (with alarms)."""
    triggers = " / ".join(i.text() for i in active_if_then(s, ws))
    blocks = []
    for b in week_blocks(s, ws, ("approved",)):
        notes = []
        if triggers:
            notes.append(f"If-then: {triggers}")
        if b.task and b.task.low_energy_version:
            notes.append(f"Low-energy version: {b.task.low_energy_version}")
        blocks.append(ExportBlock(b.id, b.title, b.start, b.end, b.tiny_step, "\n".join(notes)))
    data = blocks_to_ics(blocks, int(settings.get(s, "alarm_minutes_before")), deadlines=export_deadlines(s, ws))
    config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = config.EXPORT_DIR / f"plannner_{ws.isoformat()}.ics"
    path.write_bytes(data)
    log(s, "export_ics", {"week": ws.isoformat(), "blocks": len(blocks), "path": str(path)})
    return data, str(path)


def export_deadlines(s: Session, ws: date, now_dt: datetime | None = None) -> list[ExportDeadline]:
    """Open tasks you entered yourself that are due from week ws to 2 weeks later.

    Each gets alarms at 18:00 the evening before and 08:00 on the day (only the
    ones still in the future), so phone alarms work even if the Mac is off.
    """
    now_dt = now_dt or now()
    lo, hi = day_start(ws), day_end(ws + timedelta(days=13))
    q = select(Task).where(
        Task.status == "open", Task.source == "manual", Task.deadline.is_not(None),
        Task.deadline >= lo, Task.deadline <= hi,
    )
    out = []
    for t in s.scalars(q):
        d = local_date(t.deadline)
        alarms = [local_dt(d - timedelta(days=1), time(18, 0)), local_dt(d, time(8, 0))]
        alarms = [a for a in alarms if now_dt < a < t.deadline]
        out.append(ExportDeadline(t.id, t.title, t.deadline, alarms))
    return out


def next_week_queue(s: Session, ws: date) -> list[tuple[Task, int]]:
    """Open tasks with minutes that are NOT in week ws's plan (they'll lead next week's draft)."""
    ratios = estimate_ratios(s)
    out = []
    for t in plannable_tasks(s, ws):
        if t.week_start:  # weekly items don't carry over
            continue
        m = effective_remaining(t, ratios) - scheduled_minutes(t)
        if m > 0:
            out.append((t, m))
    return sorted(out, key=lambda x: (-x[0].carry_count, -x[1]))


def describe_load(cap: Capacity) -> str:
    return ", ".join(f"{d.strftime('%a')} {fmt_minutes(u)}/{fmt_minutes(c)}" for d, (u, c) in cap.per_day.items())
