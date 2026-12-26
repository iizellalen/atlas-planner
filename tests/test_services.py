"""End-to-end with a real (temporary) SQLite file: demo -> propose -> approve -> check-in -> re-plan."""

from datetime import datetime, time, timedelta

from conftest import local

from planner.models import Block, Task
from planner.services import catalog, checkin, demo, planning
from planner.timeutil import local_dt, week_start

# Fixed "now" so the test never depends on the real date: Saturday 28 Nov 2026, 15:00 Paris.
NOW = local_dt(datetime(2026, 11, 28).date(), time(15, 0))
WS = week_start(local(NOW).date())
NEXT = WS + timedelta(days=7)


def _load(session):
    msg = demo.load_demo(session, now_dt=NOW)
    session.flush()
    return msg


def test_demo_loads_and_current_week_is_approved(session):
    assert "Demo loaded" in _load(session)
    blocks = planning.week_blocks(session, WS)
    assert blocks and all(b.state == "approved" for b in blocks)
    assert any(b.result for b in blocks)  # fake check-ins for past days


def test_next_week_proposal_respects_fixed_events_and_caps(session):
    _load(session)
    summary = planning.generate_proposal(session, NEXT, now_dt=NOW)
    assert summary.created > 0
    blocks = planning.week_blocks(session, NEXT)
    assert all(b.state == "proposed" for b in blocks)
    busy = planning.all_busy(session, [NEXT + timedelta(days=i) for i in range(7)])
    for b in blocks:
        for f in busy:
            assert not (b.start < f.end and f.start < b.end), f"{b.title} overlaps {f.label}"
    cap = planning.capacity(session, NEXT)
    for d, (used, c) in cap.per_day.items():
        assert used <= c, f"{d}: {used} > {c}"
    # regenerate is stable for accepted blocks
    keep = blocks[0]
    planning.accept_block(session, keep.id)
    planning.generate_proposal(session, NEXT, now_dt=NOW)
    assert session.get(Block, keep.id) is not None


def test_approve_export_and_checkin_replan_cycle(session):
    _load(session)
    planning.generate_proposal(session, NEXT, now_dt=NOW)
    n = planning.approve_week(session, NEXT)
    assert n > 0
    data, path = planning.export_week_ics(session, NEXT)
    assert b"BEGIN:VALARM" in data and path.endswith(".ics")

    # Check in a block of next week whose task was never carried -> Half (½ left)
    candidates = [
        b
        for b in planning.week_blocks(session, NEXT, ("approved",))
        if b.kind not in ("gym", "backlog") and session.get(Task, b.task_id).carry_count == 0
        and session.get(Task, b.task_id).week_start is None  # weekly time-boxes (homework time) never carry
    ]
    assert candidates
    b = candidates[0]
    task = session.get(Task, b.task_id)
    later = b.end + timedelta(hours=1)
    checkin.submit_checkin(session, [checkin.CheckinEntry(b.id, "half", fraction_left=0.5)], now_dt=later)
    task = session.get(Task, b.task_id)
    assert task.status == "open" and task.carry_count == 1 and not task.needs_decision

    proposal = checkin.propose_replan(session, now_dt=later)
    added = [c for c in proposal.result.changes if c.action == "add" and c.task_id == task.id]
    queued = [c for c in proposal.result.changes if c.action == "queue" and c.task_id == task.id]
    covered = planning.schedulable_minutes(task, NEXT, planning.estimate_ratios(session)) == 0
    assert added or queued or covered  # rescheduled, queued, or already covered by later blocks
    before = len(planning.week_blocks(session, NEXT, ("approved",)))
    checkin.apply_replan(session, proposal)
    after = len(planning.week_blocks(session, NEXT, ("approved",)))
    assert after >= before


def test_anti_snowball_choices(session):
    catalog.ensure_defaults(session)
    t = catalog.add_task(session, "Big thing", est_minutes=120, carry_count=3)
    t.needs_decision = True
    session.flush()
    assert checkin.tasks_needing_decision(session) == [t]
    msg = checkin.resolve_snowball(session, t.id, "split")
    assert "Split" in msg
    parts = session.query(Task).filter(Task.title.like("Big thing%")).all()
    assert len(parts) == 2 and sum(p.remaining_minutes for p in parts) == 120
    assert not checkin.tasks_needing_decision(session)


def test_move_block_validation(session):
    _load(session)
    planning.generate_proposal(session, NEXT, now_dt=NOW)
    b = planning.week_blocks(session, NEXT)[0]
    # 08:00 on Monday is during a class -> refused
    errors = planning.move_block(session, b.id, local_dt(NEXT, time(8, 30)), b.minutes)
    assert errors and "fixed event" in errors[0]
    # a free spot (the validator decides; the plan itself may change)
    spot = next(local_dt(NEXT + timedelta(days=2), time(h, m)) for h in range(9, 22) for m in (0, 30)
                if not planning.check_placement(session, local_dt(NEXT + timedelta(days=2), time(h, m)), b.minutes, b.id))
    ok = planning.move_block(session, b.id, spot, b.minutes)
    assert ok == []
    assert session.get(Block, b.id).pinned


def test_session_commits_on_success_and_rolls_back_on_errors(db_path):
    """A finished `with session_scope()` keeps the changes; an error throws them away."""
    import pytest

    from planner.db import session_scope

    with session_scope(db_path) as s:
        catalog.add_task(s, "kept")
    with pytest.raises(ValueError):
        with session_scope(db_path) as s:
            catalog.add_task(s, "rolled back")
            raise ValueError("boom")
    with session_scope(db_path) as s:
        titles = {t.title for t in s.query(Task)}
    assert "kept" in titles and "rolled back" not in titles


def test_database_url_switch(monkeypatch, tmp_path):
    """Real mode uses DATABASE_URL when set (Postgres later); demo always stays on SQLite."""
    from planner import config

    monkeypatch.delenv("PLANNNER_DB_PATH", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u@host/plannner")
    assert config.database_url("real") == "postgresql+psycopg://u@host/plannner"
    assert config.database_url("demo").startswith("sqlite:///") and config.database_url("demo").endswith("demo.db")
    monkeypatch.delenv("DATABASE_URL")
    assert config.database_url("real").endswith("plannner.db")
