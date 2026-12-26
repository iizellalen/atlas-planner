"""Skip a class, change a meal for one day, remove a block from the week."""

from datetime import timedelta

from conftest import MON, at, local
from sqlalchemy import select

from planner import settings
from planner.models import Event
from planner.services import planning
from planner.services.imports import import_ics_bytes
from planner.web.calendar_grid import render_week, week_items


def _class(session, title="CM Chimie", hh="10:00", to="12:00", exam=False, uid="1"):
    e = Event(source="ade", uid=uid, title=title, start=at(MON, hh), end=at(MON, to), is_exam=exam)
    session.add(e)
    session.flush()
    return e


def test_skipped_class_frees_the_time_and_can_be_restored(session):
    e = _class(session)
    assert any(b.label == "CM Chimie" for b in planning.all_busy(session, [MON]))
    planning.skip_event(session, e.id)
    assert not any(b.label == "CM Chimie" for b in planning.all_busy(session, [MON]))
    assert planning.skipped_events(session, MON) == [e]
    planning.restore_event(session, e.id)
    assert any(b.label == "CM Chimie" for b in planning.all_busy(session, [MON]))


def test_exams_cannot_be_skipped(session):
    e = _class(session, exam=True)
    try:
        planning.skip_event(session, e.id)
    except ValueError:
        pass
    else:
        raise AssertionError("exam was skipped")


def test_one_day_meal_move_skip_reset(session):
    def lunch(d):
        return [(local(b.start).strftime("%H:%M"), local(b.end).strftime("%H:%M"))
                for b in planning.routine_busy(session, [d]) if b.label == "Lunch"]

    settings.set_(session, "meals", [{"title": "Lunch", "days": list(range(7)), "start": "12:00", "end": "13:00"}])
    planning.set_day_meal(session, MON, "lunch", "11:00")
    assert lunch(MON) == [("11:00", "12:00")]
    assert lunch(MON + timedelta(days=1)) == [("12:00", "13:00")]
    planning.set_day_meal(session, MON, "Lunch", mode="skip")
    assert lunch(MON) == []
    planning.set_day_meal(session, MON, "Lunch", mode="reset")
    assert lunch(MON) == [("12:00", "13:00")]


def test_grid_has_remove_buttons(session):
    _class(session)
    days, items = week_items(session, MON)
    html = str(render_week(days, items, MON, interactive=True))
    assert "/skip" in html and 'class="pw-x"' in html
    assert 'class="pw-x"' not in str(render_week(days, items, MON))


def test_skipped_class_stays_skipped_after_reimport(session):
    def ics(hh):
        return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:cm-1\r\nSUMMARY:CM Chimie\r\n"
                f"DTSTART:20261130T{hh}0000Z\r\nDTEND:20261130T120000Z\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n").encode()

    import_ics_bytes(session, "ade", ics("09"), day=MON)
    e = session.scalars(select(Event).where(Event.title == "CM Chimie")).one()
    planning.skip_event(session, e.id)
    import_ics_bytes(session, "ade", ics("09"), day=MON)
    assert e.status == "skipped"
    import_ics_bytes(session, "ade", ics("08"), day=MON)  # the class moved: it's back on the plan
    assert e.status == "active"


def test_manual_placement_may_touch_other_blocks_but_not_overlap(session):
    from planner.models import Block, Task

    t = Task(title="DM", category="homework", est_minutes=60, remaining_minutes=60)
    session.add(t)
    session.flush()
    b = Block(task_id=t.id, start=at(MON, "19:00"), end=at(MON, "20:00"), state="approved", kind="homework")
    session.add(b)
    session.flush()
    assert planning.check_placement(session, at(MON, "20:00"), 30) == []  # right after: no buffer needed
    assert planning.check_placement(session, at(MON, "18:30"), 30) == []  # right before
    assert planning.check_placement(session, at(MON, "19:45"), 30)  # overlaps
    _class(session, hh="16:00", to="18:00")
    assert planning.check_placement(session, at(MON, "18:00"), 30) == []  # right after a class


def test_change_duration_keeps_the_start(session):
    from planner.models import Block, Task

    t = Task(title="DM", category="homework", est_minutes=60, remaining_minutes=60)
    session.add(t)
    session.flush()
    b = Block(task_id=t.id, start=at(MON, "19:00"), end=at(MON, "20:00"), state="proposed", kind="homework")
    session.add(b)
    session.flush()
    assert planning.move_block(session, b.id, b.start, 95) == []
    assert b.start == at(MON, "19:00") and b.minutes == 95
