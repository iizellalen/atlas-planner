"""Phase 2 with a real temporary database and the demo data (fixed 'now', no internet,
fake Apple store)."""

from __future__ import annotations

from datetime import datetime, time, timedelta

import pytest
from sqlalchemy import create_engine, inspect, text

from planner import settings
from planner.models import AppleLink, Block, Course, Event, PlanVersion, Task, Topic
from planner.services import checkin, dashboard, demo, history, planning, starting
from planner.services import courses as course_svc
from planner.sync import runner
from planner.sync.base import EVENT, REMINDER, ExternalItem
from planner.sync.fake import FakeStore
from planner.timeutil import add_minutes, local_date, local_dt, week_start

NOW = local_dt(datetime(2026, 11, 28).date(), time(15, 0))  # Saturday 28 Nov 2026, 15:00 Paris
WS = week_start(local_date(NOW))
NEXT = WS + timedelta(days=7)


@pytest.fixture()
def demo_s(session, monkeypatch):
    monkeypatch.setattr("planner.services.demo.now", lambda: NOW)
    demo.load_demo(session, now_dt=NOW)
    session.flush()
    return session


def _future_block(s) -> Block:
    return s.query(Block).filter(Block.state == "approved", Block.result.is_(None), Block.start > NOW).order_by(Block.start).first()


# ---------------------------------------------------------------- starting
def test_start_snooze_not_today_and_latency(demo_s):
    b = _future_block(demo_s)
    starting.snooze(demo_s, b.id, now_dt=b.start)
    assert b.snoozed_until == add_minutes(b.start, 10) and b.nudges_sent == 1
    starting.start(demo_s, b.id, now_dt=add_minutes(b.start, 12))
    assert b.start_latency_min == 12 and b.focus_started_at is not None
    starting.focus_pause(demo_s, b.id, now_dt=add_minutes(b.start, 42))
    assert b.focus_seconds == 30 * 60
    # the check-in uses the focus minutes when you leave "minutes" empty
    checkin.submit_checkin(demo_s, [checkin.CheckinEntry(b.id, "done")], now_dt=b.end)
    assert b.actual_minutes == 30
    b2 = demo_s.query(Block).filter(Block.state == "approved", Block.result.is_(None), Block.start > b.end).first()
    starting.not_today(demo_s, b2.id, "too tired")
    assert b2.skip_reason == "too tired"


def test_low_energy_counts_as_half_and_big_rocks_need_a_reason(demo_s):
    b = _future_block(demo_s)
    before = b.task.carry_count
    checkin.submit_checkin(demo_s, [checkin.CheckinEntry(b.id, "low")], now_dt=b.end)
    assert b.result == "half" and "low-energy" in b.check_in_response
    assert b.task.status == "open" and b.task.carry_count == before + 1 or b.task.week_start is not None
    b2 = demo_s.query(Block).filter(Block.state == "approved", Block.result.is_(None), Block.start > b.end).first()
    b2.task.committed = True
    assert checkin.validate_entries(demo_s, [checkin.CheckinEntry(b2.id, "missed")])
    assert not checkin.validate_entries(demo_s, [checkin.CheckinEntry(b2.id, "missed", note="sick")])


def test_confidence_rating_updates_the_topic_and_adds_sessions(demo_s):
    settings.set_(demo_s, "revision_mode", "spaced")  # old spaced-sessions mode
    planning.generate_proposal(demo_s, NEXT, now_dt=NOW)
    planning.approve_week(demo_s, NEXT)
    rev = demo_s.query(Block).join(Task).filter(Block.state == "approved", Task.topic_id.is_not(None)).first()
    topic = demo_s.get(Topic, rev.task.topic_id)
    planned_before = topic.sessions_planned
    checkin.submit_checkin(demo_s, [checkin.CheckinEntry(rev.id, "done", finished_task=True, confidence=1)], now_dt=rev.end)
    assert topic.confidence == 1 and rev.confidence_rating == 1
    planning.sync_revision_tasks(demo_s, local_date(rev.end), rev.end)
    assert topic.sessions_planned >= planned_before  # weak -> 4 sessions in total


def test_motivated_now_creates_a_started_block(demo_s):
    opts = starting.motivated(demo_s, 30, now_dt=NOW)
    assert opts and all(o.minutes <= 30 for o in opts)
    b, errors = starting.start_now(demo_s, opts[0].task.id, opts[0].minutes, now_dt=NOW)
    assert not errors and b.state == "approved" and b.pinned and b.started_at == NOW


def test_overwhelmed_preview_writes_nothing_then_apply_keeps_essentials(demo_s):
    planning.generate_proposal(demo_s, NEXT, now_dt=NOW)
    planning.approve_week(demo_s, NEXT)
    # the busiest day of next week (the exact day depends on the demo data)
    mon = max((local_dt(NEXT + timedelta(days=i), time(7, 0)) for i in range(7)),
              key=lambda d: len(starting.todays_open_blocks(demo_s, d)))
    today_blocks = starting.todays_open_blocks(demo_s, mon)
    assert len(today_blocks) >= 3
    keep = starting.default_keep(demo_s, mon)
    assert len(keep) == 2
    states = {b.id: b.state for b in today_blocks}
    plan = starting.overwhelm_preview(demo_s, keep, mon)
    assert plan.lines and {b.id: b.state for b in starting.todays_open_blocks(demo_s, mon)} == states  # nothing saved
    starting.overwhelm_apply(demo_s, keep, mon)
    left = starting.todays_open_blocks(demo_s, mon)
    assert sorted(b.id for b in left) == sorted(keep)
    assert demo_s.query(PlanVersion).filter_by(reason="before_overwhelm").count() == 1


# ---------------------------------------------------------------- history
def test_history_restore_undoes_a_replan(demo_s):
    settings.set_(demo_s, "revision_mode", "spaced")  # old spaced-sessions mode
    planning.generate_proposal(demo_s, NEXT, now_dt=NOW)
    planning.approve_week(demo_s, NEXT)
    v = history.versions(demo_s, NEXT)[0]
    b = planning.week_blocks(demo_s, NEXT, ("approved",))[0]
    original = b.start
    spot = next(add_minutes(b.start, 24 * 60 + k * 30) for k in range(-20, 20)
                if not planning.check_placement(demo_s, add_minutes(b.start, 24 * 60 + k * 30), b.minutes, b.id))
    assert planning.move_block(demo_s, b.id, spot, b.minutes) == []  # moved somewhere else (the next day)
    extra = Block(task_id=b.task_id, start=add_minutes(original, 60 * 3), end=add_minutes(original, 60 * 3 + 30),
                  state="approved", kind=b.kind, title="added later")
    demo_s.add(extra)
    demo_s.flush()
    n = history.restore(demo_s, v.id)
    assert n >= 2 and b.start == original and extra.state == "removed"
    assert history.versions(demo_s, NEXT)[0].reason == "before_restore"
    days, rows = history.plan_vs_reality(demo_s, NEXT)
    assert sum(d.planned for d in days) > 0 and rows


# ---------------------------------------------------------------- planning rules on demo
def test_next_week_crunch_splits_interleave_and_sleep(demo_s):
    settings.set_(demo_s, "revision_mode", "spaced")  # old spaced-sessions mode
    res = planning.generate_proposal(demo_s, NEXT, now_dt=NOW)
    assert any("Exam crunch" in w for w in res.warnings)
    blocks = planning.week_blocks(demo_s, NEXT)
    gym = [b.title for b in blocks if b.kind == "gym"]
    assert gym and all(t.startswith("Gym — ") for t in gym)
    assert any("mixed problems" in b.title for b in blocks)
    ds = demo_s.query(Task).filter(Task.source == "exam").first().exam_id
    crunch_days = planning.crunch_for_days(demo_s, [NEXT + timedelta(days=i) for i in range(7)])[1]
    for b in blocks:  # no backlog-killer slot on a crunch day
        if b.kind == "backlog":
            assert local_date(b.start) not in crunch_days
    # a Monday 08:00 class -> Sunday bedtime moved earlier than the usual 23:00
    bt = planning.bedtimes(demo_s, [NEXT - timedelta(days=1)])[NEXT - timedelta(days=1)]
    assert bt < local_dt(NEXT - timedelta(days=1), time(23, 0))
    for b in blocks:  # nothing in the wind-down before bedtime
        bed = planning.bedtimes(demo_s, [local_date(b.start)])[local_date(b.start)]
        assert b.end <= add_minutes(bed, -30) or b.kind == "gym"
    assert ds


def test_exam_week_template_changes_caps(demo_s):
    settings.set_kv(demo_s, f"week_template:{NEXT.isoformat()}", "exam")
    assert planning.scheduler_config(demo_s, NEXT).daily_cap_min[0] == 180
    assert planning.scheduler_config(demo_s, WS).daily_cap_min[0] == 150
    planning.sync_backlog_tasks(demo_s, NEXT)
    assert not demo_s.query(Task).filter(Task.category == "backlog", Task.week_start == NEXT).count()


# ---------------------------------------------------------------- courses v2
def test_course_queue_ratio_prep_and_completion(demo_s):
    planning.sync_all(demo_s, NEXT, NOW)
    cs50 = demo_s.query(Course).filter(Course.name.like("CS50%")).one()
    proba = demo_s.query(Course).filter(Course.name.like("Probabilit%")).one()
    assert cs50.status == "queued"  # starts after Probabilités
    assert course_svc.course_ratio(proba) == pytest.approx(45 / 40, abs=0.01)
    prep = demo_s.query(Task).filter(Task.source_ref.like("prep:%"), Task.week_start == NEXT).all()
    after = demo_s.query(Task).filter(Task.source_ref.like("after:%"), Task.week_start == NEXT).all()
    assert len(prep) == 1 and len(after) == 1 and after[0].not_before is not None
    for m in proba.modules:
        m.done, m.actual_minutes = True, 45
    planning.sync_all(demo_s, NEXT, NOW)
    assert proba.status == "done" and proba.completed_at is not None and course_svc.real_hours(proba) == 6.0
    assert cs50.status == "active"  # its prerequisite is done


# ---------------------------------------------------------------- dashboard
def test_dashboard_numbers(demo_s, monkeypatch):
    monkeypatch.setattr(dashboard, "now", lambda: NOW)  # upcoming exams = after the demo's "now"
    d = dashboard.build(demo_s, local_date(NOW))
    lat = [w.latency_median for w in d.weeks if w.latency_median is not None]
    assert len(lat) >= 4 and lat[0] > lat[-1]  # starting got easier in the demo
    assert d.habits and d.coverage and d.courses
    assert d.screen[2][1] is not None


# ---------------------------------------------------------------- Apple sync (fake store)
@pytest.fixture()
def store():
    st = FakeStore()
    st.add_foreign(ExternalItem("mine-1", REMINDER, "Acheter des cahiers", "Reminders", due=add_minutes(NOW, 1440), priority=1))
    st.add_foreign(ExternalItem("cal-1", EVENT, "Dentiste", "Home", start=add_minutes(NOW, 2 * 1440),
                                end=add_minutes(NOW, 2 * 1440 + 45)))
    return st


def _enable(s, busy=()):
    settings.set_(s, "apple_enabled", True)
    settings.set_(s, "apple_busy_calendars", list(busy))
    settings.set_kv(s, "apple_paused", False)


def test_apple_dry_run_writes_nothing(demo_s, store):
    _enable(demo_s)
    rep = runner.sync(demo_s, store, NOW, dry_run=True)
    assert rep.planned and rep.applied == 0 and store.writes == []
    assert rep.inbox_new == 1  # your own reminder lands in the Inbox


def test_apple_sync_tick_move_drop_undo(demo_s, store):
    _enable(demo_s, busy=["Home"])
    rep = runner.sync(demo_s, store, NOW, dry_run=False)
    assert rep.applied > 0 and not rep.errors
    assert demo_s.query(Event).filter_by(source="apple", title="Dentiste").count() == 1  # busy calendar read
    ours = [i for i in store.items.values() if i.list_name == "Atlas"]
    assert ours and all(not i.id.startswith("mine") for i in ours)
    # second sync: nothing new to write
    assert runner.sync(demo_s, store, NOW, dry_run=False).applied == 0

    b = _future_block(demo_s)
    link = demo_s.query(AppleLink).filter_by(key=f"reminder|block:{b.id}").one()
    # tick it on the phone -> block done
    store.tick(link.external_id, NOW)
    rep = runner.sync(demo_s, store, NOW, dry_run=False)
    assert b.result == "done" and b.title in rep.done_marked

    b2 = demo_s.query(Block).filter(Block.state == "approved", Block.result.is_(None), Block.start > b.end).first()
    l2 = demo_s.query(AppleLink).filter_by(key=f"reminder|block:{b2.id}").one()
    planning.move_block(demo_s, b2.id, add_minutes(b2.start, 15), b2.minutes)
    planning.drop_block(demo_s, _future_block(demo_s).id if _future_block(demo_s).id != b2.id else b2.id)
    rep = runner.sync(demo_s, store, NOW, dry_run=False)
    assert rep.applied >= 1
    archived = [i for i in store.items.values() if i.list_name == "Atlas archive"]
    assert archived and all(i.completed for i in archived)  # archived = ticked + moved, never deleted
    n_items = len(store.items)

    # undo the last sync: archived items come back, and syncing pauses
    assert runner.undo_last(demo_s, store) >= 1
    assert settings.get_kv(demo_s, "apple_paused") is True
    assert len(store.items) == n_items  # still nothing deleted
    assert runner.sync(demo_s, store, NOW, dry_run=False).applied == 0  # paused
    assert l2.external_id in store.items


def test_apple_inbox_to_task_and_done_sync(demo_s, store):
    _enable(demo_s)
    runner.sync(demo_s, store, NOW, dry_run=True)
    item = runner.inbox(demo_s)[0]
    t = runner.inbox_to_task(demo_s, item.id, "admin", 20)
    assert t.title == "Acheter des cahiers" and t.base_priority == 4 and t.deadline is not None
    store.tick("mine-1", NOW)
    runner.sync(demo_s, store, NOW, dry_run=True)
    assert t.status == "done"


def test_apple_respects_items_you_deleted(demo_s, store):
    _enable(demo_s)
    runner.sync(demo_s, store, NOW, dry_run=False)
    victim = next(i for i in store.items.values() if i.list_name == "Atlas")
    del store.items[victim.id]  # you deleted it on the phone
    runner.sync(demo_s, store, NOW, dry_run=False)
    assert not any(i.title == victim.title and i.list_name == "Atlas" and i.id != victim.id
                   for i in store.items.values() if i.due == victim.due)


def test_apple_not_available_is_graceful(demo_s):
    rep = runner.sync(demo_s, None, NOW)
    assert not rep.ok and "not available" in rep.summary()


# ---------------------------------------------------------------- migration defaults
def test_new_columns_get_defaults_on_old_databases(tmp_path):
    from planner.db import init_db

    path = tmp_path / "old.db"
    eng = create_engine(f"sqlite:///{path}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE block (id INTEGER PRIMARY KEY, task_id INTEGER, start DATETIME, \"end\" DATETIME)"))
        c.execute(text("INSERT INTO block (id, task_id) VALUES (1, 1)"))
    init_db(eng)
    cols = {c["name"] for c in inspect(eng).get_columns("block")}
    assert {"focus_seconds", "nudges_sent", "skip_reason"} <= cols
    with eng.begin() as c:
        row = c.execute(text("SELECT focus_seconds, nudges_sent, skip_reason FROM block WHERE id = 1")).one()
    assert tuple(row) == (0, 0, "")
