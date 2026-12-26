"""Open-ended courses: no length, no modules, no target date; a weekly time budget; you mark them done."""

from __future__ import annotations

from datetime import date, timedelta

from conftest import at
from sqlalchemy import select

from planner import settings
from planner.models import Block, Course, Task
from planner.services import catalog, checkin, planning
from planner.services import courses as course_svc

WS = date(2026, 12, 7)  # Monday
NEXT = WS + timedelta(days=7)
NOW = at(date(2026, 12, 5), "12:00")


def _leetcode(s, **kw):
    args = dict(category="Informatique", priority=2, weekly_minutes=60, max_session_min=30,
                preferred_slots=[{"weekday": 5, "start": "09:30", "end": "12:30"}], open_ended=True)
    args.update(kw)
    return catalog.add_course(s, "LeetCode", "self_paced", **args)


def _weekly(s, c):
    return list(s.scalars(select(Task).where(Task.course_id == c.id).order_by(Task.id)))


def test_new_flag_defaults_to_false(session):
    c = catalog.add_course(session, "CS50", "self_paced", modules=[("Week 0", 60)])
    assert c.open_ended is False


def test_one_weekly_task_per_week_idempotent(session):
    c = _leetcode(session)
    course_svc.sync_courses(session, WS, NOW)
    course_svc.sync_courses(session, WS, NOW)  # re-run: nothing new
    session.flush()
    tasks = _weekly(session, c)
    assert len(tasks) == 1
    t = tasks[0]
    assert (t.category, t.source, t.source_ref) == ("course", "course", f"ongoing:{c.id}:{WS.isoformat()}")
    assert t.est_minutes == t.remaining_minutes == 60 and t.week_start == WS and t.module_id is None
    assert t.exact_start is None  # flexible time, not pinned
    course_svc.sync_courses(session, NEXT, NOW)
    session.flush()
    assert [x.week_start for x in _weekly(session, c)] == [WS, NEXT]


def test_weekly_task_is_placed_like_a_module_task(session):
    c = _leetcode(session, forbidden_slots=[{"weekday": 0, "start": "19:30", "end": "22:30"}])
    course_svc.sync_courses(session, WS, NOW)
    session.flush()
    item = planning.task_item(_weekly(session, c)[0], session, 60, NOW)
    assert item.exact_start is None and item.max_block == 30
    assert [sl.weekday for sl in item.preferred_slots] == [5] and [sl.weekday for sl in item.forbidden_slots] == [0]


def test_unfinished_weekly_task_is_missed_without_carry(session):
    c = _leetcode(session)
    course_svc.sync_courses(session, WS, NOW)
    session.flush()
    t = _weekly(session, c)[0]
    t.remaining_minutes = 20  # 40 of 60 done
    planning.close_past_weekly_tasks(session, NEXT, at(NEXT, "08:00"))
    assert t.status == "missed" and t.carry_count == 0


def test_half_session_counts_as_a_start_and_does_not_snowball(session):
    c = _leetcode(session)
    course_svc.sync_courses(session, WS, NOW)
    session.flush()
    t = _weekly(session, c)[0]
    b = Block(task_id=t.id, start=at(WS, "20:00"), end=at(WS, "20:30"), state="approved", kind="course", title=t.title)
    session.add(b)
    session.flush()
    checkin.submit_checkin(session, [checkin.CheckinEntry(b.id, "half", fraction_left=0.5)], now_dt=at(WS, "22:30"))
    session.refresh(t)
    assert t.carry_count == 0 and t.status == "open" and planning.has_started(t)
    assert b.actual_minutes == 15  # real minutes logged


def test_mark_done_stops_tasks_logs_date_and_real_hours(session):
    c = _leetcode(session)
    course_svc.sync_courses(session, WS, NOW)
    session.flush()
    t = _weekly(session, c)[0]
    done = Block(task_id=t.id, start=at(WS, "20:00"), end=at(WS, "20:45"), state="approved", kind="course",
                 title=t.title, result="done", actual_minutes=45)
    future = Block(task_id=t.id, start=at(WS + timedelta(days=2), "20:00"), end=at(WS + timedelta(days=2), "20:15"),
                   state="approved", kind="course", title=t.title)
    session.add_all([done, future])
    session.flush()
    when = at(WS, "22:00")
    assert course_svc.mark_done(session, c.id, when) == "LeetCode"
    assert c.status == "done" and c.completed_at == when
    assert t.status == "dropped" and future.state == "dropped" and done.result == "done"
    assert course_svc.real_hours(c) == 0.8  # 45 min from the finished block (no modules)
    course_svc.sync_courses(session, NEXT, NOW)
    session.flush()
    assert len(_weekly(session, c)) == 1  # no new weekly task


def test_open_ended_ignored_by_max_active_and_never_queued(session):
    settings.set_(session, "max_active_courses", 1)
    a = catalog.add_course(session, "A", "self_paced", priority=3, modules=[("m", 45)])
    b = catalog.add_course(session, "B", "self_paced", priority=2, modules=[("m", 45)])
    lc = _leetcode(session)
    lc.status = "queued"  # e.g. restored from the archive
    course_svc.sync_courses(session, WS, NOW)
    assert (a.status, b.status, lc.status) == ("active", "queued", "active")


def test_open_ended_paused_by_exam_crunch(session):
    _leetcode(session)
    keep = _leetcode(session, priority=4)
    keep.name = "Big rock course"
    catalog.add_manual_exam(session, "DS Maths", "Maths", at(WS + timedelta(days=2), "13:30"), at(WS + timedelta(days=2), "15:30"))
    course_svc.sync_courses(session, WS, NOW)
    session.flush()
    titles = {t.title for t in planning.plannable_tasks(session, WS, NOW) if t.category == "course"}
    assert titles == {"Big rock course"}  # priority 2 pauses in the crunch, like other low-priority courses


def test_week_progress_and_totals(session):
    c = _leetcode(session)
    course_svc.sync_courses(session, WS, NOW)
    session.flush()
    t = _weekly(session, c)[0]
    session.add(Block(task_id=t.id, start=at(WS, "20:00"), end=at(WS, "20:40"), state="approved", kind="course",
                      title=t.title, result="done", actual_minutes=40))
    session.flush()
    assert course_svc.week_progress(session, c, WS) == (40, 60)
    assert course_svc.real_minutes(session, c) == 40
    assert course_svc.open_ended_weekly_total(session) == 60


def test_regular_courses_unchanged(session):
    """Self-paced and fixed courses still get exactly their module / prep tasks."""
    reg = catalog.add_course(session, "Probas", "self_paced", priority=2, weekly_minutes=80,
                             modules=[("L1", 40), ("L2", 40), ("L3", 40)])
    fixed = catalog.add_course(session, "Atelier", "fixed", sessions=[{"weekday": 2, "start_time": "18:00",
                                                                       "duration_min": 60}])
    fixed.sessions[0].prep_min = 15
    _leetcode(session)
    course_svc.sync_courses(session, WS, NOW)
    session.flush()
    reg_refs = sorted(t.source_ref for t in session.scalars(select(Task).where(Task.course_id == reg.id)))
    assert reg_refs == [f"module:{m.id}" for m in reg.modules[:2]]  # 80 min/week -> 2 modules
    assert [t.source_ref.split(":")[0] for t in session.scalars(select(Task).where(Task.course_id == fixed.id))] == ["prep"]
    reg.modules[0].done, reg.modules[0].actual_minutes = True, 50
    assert course_svc.real_hours(reg) == 0.8 and reg.status == "active"
    assert course_svc.finish_estimate(reg, WS) is not None


def test_course_model_has_no_duplicates_across_two_courses(session):
    a, b = _leetcode(session), _leetcode(session)
    course_svc.sync_courses(session, WS, NOW)
    session.flush()
    assert len(_weekly(session, a)) == len(_weekly(session, b)) == 1
    assert session.scalars(select(Course).where(Course.open_ended.is_(True))).all() == [a, b]


# --------------------------------------------------------------------------- web
from test_web import client, demo_db  # noqa: E402,F401  (fixtures)

from planner.db import session_scope  # noqa: E402


def test_add_open_ended_from_the_form_and_mark_done(client, demo_db):  # noqa: F811
    page = client.get("/courses").text
    assert 'value="open"' in page and "Open-ended (just hours per week)" in page
    client.post("/courses/add/self_paced", data={
        "name": "Rust book", "how": "open", "pace": "45", "max_session": "30", "priority": "2", "category": "Info",
        "total_h": "10", "modules": "Intro ; 30", "target": "2027-01-01"})  # ignored for open-ended
    with session_scope(demo_db) as s:
        c = s.scalars(select(Course).where(Course.name == "Rust book")).one()
        assert c.open_ended and not c.modules and c.target_date is None and c.weekly_minutes == 45
        cid = c.id
    page = client.get("/courses").text
    assert "45 min/week · this week 0/45 min done · 0 min total so far · started" in page
    assert "Open-ended: " in page and "min/week in total" in page  # header total
    assert f'action="/courses/{cid}/done"' in page
    client.post(f"/courses/{cid}/done")
    with session_scope(demo_db) as s:
        c = s.get(Course, cid)
        assert c.status == "done" and c.completed_at is not None
    assert "Rust book</b> — finished" in client.get("/courses").text


def test_demo_has_open_ended_courses(demo_db):  # noqa: F811
    with session_scope(demo_db) as s:
        names = {c.name: c for c in s.scalars(select(Course).where(Course.open_ended.is_(True)))}
        assert "LeetCode" in names and len(names) == 2
        assert names["LeetCode"].weekly_minutes == 60 and names["LeetCode"].priority == 2
