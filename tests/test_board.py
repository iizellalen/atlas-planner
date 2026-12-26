"""Phase 2: one validator for manual placements (drag, quick-add, assistant), the tray, quick-add."""

from datetime import date, time, timedelta

from conftest import at

from planner.engine.estimate import estimate_minutes
from planner.models import Block, Event, Task
from planner.services import board

WS = date(2026, 12, 7)  # a Monday
NOW = at(date(2026, 12, 5), "12:00")  # the Saturday before


def _setup(session):
    session.add(Event(source="ade", uid="c1", title="Maths", kind="CM", start=at(WS, "14:00"), end=at(WS, "16:00"),
                      is_fixed=True))
    t = Task(title="DM physique", category="homework", est_minutes=150, remaining_minutes=150, base_priority=3)
    session.add(t)
    session.flush()
    return t


def test_place_task_creates_a_pinned_proposed_block(session):
    t = _setup(session)
    r = board.place_block(session, WS, f"task:{t.id}", WS, time(16, 10), 45, now_dt=NOW)
    assert r.ok, r.reason
    b = session.get(Block, r.block_id)
    assert b.state == "proposed" and b.pinned and b.locked and b.minutes == 45 and b.task_id == t.id


def test_place_refuses_with_a_clear_reason_and_writes_nothing(session):
    t = _setup(session)
    for start, minutes, word in [(time(15, 0), 30, "fixed event"), 
                                 (time(16, 12), 30, "5-minute"), (time(6, 0), 30, "hours")]:
        r = board.place_block(session, WS, f"task:{t.id}", WS, start, minutes, now_dt=NOW)
        assert not r.ok and word in r.reason, (start, r.reason)
    assert not session.query(Block).count()
    r = board.place_block(session, WS, f"task:{t.id}", WS + timedelta(days=9), time(18, 0), 30, now_dt=NOW)
    assert not r.ok and "week" in r.reason
    r = board.place_block(session, WS, f"task:{t.id}", WS, time(18, 0), 30, now_dt=at(WS, "19:00"))
    assert not r.ok and "passed" in r.reason


def test_moving_a_block_pins_it_and_an_approved_block_needs_confirmation(session):
    t = _setup(session)
    b = Block(task_id=t.id, start=at(WS, "18:00"), end=at(WS, "19:00"), state="approved", kind="homework", title=t.title)
    session.add(b)
    session.flush()
    r = board.place_block(session, WS, f"block:{b.id}", WS + timedelta(days=1), time(20, 0), 60, now_dt=NOW)
    assert not r.ok and r.needs_confirm and b.start == at(WS, "18:00")  # nothing changed yet
    r = board.place_block(session, WS, f"block:{b.id}", WS + timedelta(days=1), time(20, 0), 60, now_dt=NOW,
                          confirmed=True)
    assert r.ok and b.start == at(WS + timedelta(days=1), "20:00") and b.pinned and b.state == "approved"


def test_check_is_the_same_validator_without_writing(session):
    t = _setup(session)
    assert board.check_block(session, WS, f"task:{t.id}", WS, time(16, 10), 45, now_dt=NOW).ok
    assert not board.check_block(session, WS, f"task:{t.id}", WS, time(15, 0), 45, now_dt=NOW).ok
    assert not session.query(Block).count()


def test_unplace_removes_only_a_manual_proposed_block(session):
    t = _setup(session)
    r = board.place_block(session, WS, f"task:{t.id}", WS, time(18, 0), 45, now_dt=NOW)
    assert board.unplace(session, r.block_id) == []
    assert session.get(Block, r.block_id) is None
    b = Block(task_id=t.id, start=at(WS, "18:00"), end=at(WS, "19:00"), state="approved", kind="homework", title=t.title)
    session.add(b)
    session.flush()
    assert board.unplace(session, b.id)  # approved: refused (drop it instead)


def test_tray_sections_split_tasks_into_sessions(session):
    t = _setup(session)
    session.add(Task(title="Call the CAF", category="admin", est_minutes=15, remaining_minutes=15))
    session.add(Task(title="CS50 week 3", category="course", est_minutes=90, remaining_minutes=90))
    session.flush()
    tray = board.tray(session, WS, now_dt=NOW)
    assert [r.title for r in tray["reminders"]] == ["Call the CAF"]
    assert [r.title for r in tray["courses"]] == ["CS50 week 3", "CS50 week 3"]
    dm = [r for r in tray["tasks"] if r.task_id == t.id]
    assert [(r.part, r.parts, r.minutes) for r in dm] == [(1, 3, 50), (2, 3, 50), (3, 3, 50)]
    assert dm[0].label == "DM physique 1/3, ~50 min"
    # place the first session: it shows as placed (greyed), the others stay draggable
    board.place_block(session, WS, f"task:{t.id}", WS, time(18, 0), 50, now_dt=NOW)
    dm = [r for r in board.tray(session, WS, now_dt=NOW)["tasks"] if r.task_id == t.id]
    assert [r.placed for r in dm] == [True, False, False]


def test_quick_add_creates_task_and_block_or_nothing(session):
    _setup(session)
    r = board.quick_add(session, WS, "Email the prof", "admin", None, WS, time(18, 0), now_dt=NOW)
    assert r.ok
    t = session.get(Block, r.block_id).task
    assert t.title == "Email the prof" and t.est_source == "heuristic" and t.est_minutes == estimate_minutes(
        "Email the prof", "admin")
    n = session.query(Task).count()
    r = board.quick_add(session, WS, "Read chapter", "other", 30, WS, time(15, 0), now_dt=NOW)
    assert not r.ok and "fixed event" in r.reason
    assert session.query(Task).count() == n  # invalid -> no task left behind


def test_tray_add_without_time_just_creates_the_task(session):
    r = board.add_item(session, WS, "reminders", "Buy a lab coat", None, None, 2, None, None, now_dt=NOW)
    assert r.ok and r.block_id is None
    t = session.query(Task).filter_by(title="Buy a lab coat").one()
    assert t.category == "admin" and t.est_source == "heuristic"


def test_heuristic_estimates_are_deterministic_and_on_the_grid():
    assert estimate_minutes("Reply to email", "admin") == 15
    assert estimate_minutes("DM de physique", "homework") == 90
    for title, cat in [("x", "other"), ("Révision séries", "revision"), ("Rapport TP", "homework")]:
        m = estimate_minutes(title, cat)
        assert m % 5 == 0 and 5 <= m <= 240 and m == estimate_minutes(title, cat)
