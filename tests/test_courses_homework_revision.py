"""Delete a course, daily Homework time, general revision for exams without topics."""

from datetime import datetime, time, timedelta

from conftest import local
from sqlalchemy import select

from planner import settings
from planner.models import Course, Exam, Task, Topic
from planner.services import catalog, demo, planning
from planner.services.courses import delete_course
from planner.timeutil import local_date, local_dt, week_start

NOW = local_dt(datetime(2026, 11, 28).date(), time(15, 0))  # Saturday
NEXT = week_start(local(NOW).date()) + timedelta(days=7)  # Mon 30 Nov


def _demo(session):
    demo.load_demo(session, now_dt=NOW)
    session.flush()


def test_delete_course_drops_its_open_tasks_and_blocks(session):
    _demo(session)
    catalog.add_course(session, "Algo", "self_paced", "", "", 3, modules=[("A", 30), ("B", 30)], weekly_minutes=60,
                       target_date=NEXT + timedelta(weeks=4), start_date=NEXT)
    planning.generate_proposal(session, NEXT, now_dt=NOW)
    c = session.scalars(select(Course).where(Course.name == "Algo")).one()
    tasks = list(session.scalars(select(Task).where(Task.course_id == c.id)))
    assert tasks and any(t.blocks for t in tasks)
    assert delete_course(session, c.id) == "Algo"
    assert session.get(Course, c.id) is None
    for t in tasks:
        assert t.status == "dropped" and t.course_id is None and t.module_id is None
        assert all(b.state == "dropped" for b in t.blocks)
    assert delete_course(session, 999) is None


def test_homework_time_every_weekday_one_block_on_its_day(session):
    _demo(session)
    planning.generate_proposal(session, NEXT, now_dt=NOW)
    hw = list(session.scalars(select(Task).where(Task.source == "homework_time", Task.week_start == NEXT)))
    assert sorted(local_date(t.not_before).weekday() for t in hw) == [0, 1, 2, 3, 4]  # Mon–Fri, not the weekend
    for t in hw:
        blocks = [b for b in t.blocks if b.state == "proposed"]
        assert len(blocks) == 1 and blocks[0].minutes == 60
        assert local_date(blocks[0].start) == t.preferred_date


def test_homework_time_minutes_setting_and_off(session):
    settings.set_(session, "homework_time_min", 90)
    planning.generate_proposal(session, NEXT, now_dt=NOW)
    assert {t.est_minutes for t in session.scalars(select(Task).where(Task.source == "homework_time"))} == {90}
    settings.set_(session, "homework_time_min", 0)
    planning.sync_homework_time(session, NEXT + timedelta(days=7))
    assert not list(session.scalars(select(Task).where(Task.source == "homework_time", Task.week_start == NEXT + timedelta(days=7))))


def test_past_homework_time_day_is_closed(session):
    planning.generate_proposal(session, NEXT, now_dt=NOW)
    wed = local_dt(NEXT + timedelta(days=2), time(12, 0))
    planning.sync_all(session, NEXT, wed)
    hw = {local_date(t.not_before).weekday(): t for t in session.scalars(select(Task).where(Task.source == "homework_time"))}
    assert hw[0].status in ("missed", "dropped") and hw[1].status in ("missed", "dropped")
    assert hw[2].status == "open"  # today is still on


def _exam(session, subject="Mécanique", days=8, coef=1.5):
    e = Exam(title=f"DS {subject}", subject=subject, date=local_dt(local(NOW).date() + timedelta(days=days), time(10, 15)),
             status="confirmed", coefficient=coef)
    session.add(e)
    session.flush()
    return e


def test_exam_without_topics_gets_general_revision(session):
    _demo(session)
    settings.set_(session, "revision_mode", "spaced")  # old spaced-sessions mode (after the demo load resets settings)
    e = _exam(session)
    planning.generate_proposal(session, NEXT, now_dt=NOW)
    rev = list(session.scalars(select(Task).where(Task.exam_id == e.id, Task.status == "open")))
    assert len(rev) == 3 and all("general" in t.title for t in rev)  # coefficient 1.5 -> 3 sessions
    assert all(t.preferred_date < local_date(e.date) for t in rev)
    assert any(b.kind == "revision" for b in planning.week_blocks(session, NEXT))


def test_general_revision_replaced_once_a_topic_is_ready(session):
    settings.set_(session, "revision_mode", "spaced")  # old spaced-sessions mode
    e = _exam(session, coef=2.0)
    planning.sync_all(session, NEXT, NOW)
    assert len(list(session.scalars(select(Task).where(Task.exam_id == e.id, Task.status == "open")))) == 4
    session.add(Topic(exam_id=e.id, name="Cinématique", status="kept", confidence=3, rated=True))
    session.flush()
    session.expire_all()
    planning.sync_all(session, NEXT, NOW)
    open_rev = list(session.scalars(select(Task).where(Task.exam_id == e.id, Task.status == "open")))
    assert open_rev and all("Cinématique" in t.title for t in open_rev)
