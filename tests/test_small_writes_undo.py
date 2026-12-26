"""Decision 7: small writes from Claude (tasks add / done / half, checkin, memory add) happen right
away, are recorded as done SecretaryActions with their origin, and can be undone exactly."""

from __future__ import annotations

import contextlib
import io
import json
from datetime import timedelta

import pytest

from planner import cli
from planner.db import session_scope
from planner.models import Block, MemoryFact, SecretaryAction, Task
from planner.secretary import actions
from planner.timeutil import local_date, now, to_local


def run(db_path, *argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cli.main(["--db", str(db_path), *argv])
    return code, json.loads(buf.getvalue())


@pytest.fixture()
def origin(monkeypatch):
    monkeypatch.setenv("ATLAS_ORIGIN", "chat:t1")


@pytest.fixture()
def started(db_path):
    """A task with an approved block that started 1 h ago and another one tomorrow."""
    with session_scope(db_path) as s:
        t = Task(title="DM Physique", category="homework", est_minutes=120, remaining_minutes=120)
        s.add(t)
        s.flush()
        b1 = Block(task_id=t.id, title=t.title, state="approved", start=now() - timedelta(hours=1),
                   end=now() - timedelta(minutes=1))
        b2 = Block(task_id=t.id, title=t.title, state="approved", start=now() + timedelta(days=1),
                   end=now() + timedelta(days=1, hours=1))
        s.add_all([b1, b2])
        s.flush()
        return t.id, b1.id, b2.id


def _undo_last(db_path, kind):
    with session_scope(db_path) as s:
        a = s.query(SecretaryAction).filter_by(kind=kind).order_by(SecretaryAction.id.desc()).first()
        assert a.status == "done" and a.origin == "chat:t1"
        assert actions.undo(s, a.id)


def _state(db_path, tid):
    with session_scope(db_path) as s:
        t = s.get(Task, tid)
        return (t.status, t.remaining_minutes, t.carry_count, sorted((b.id, b.state, b.result) for b in t.blocks))


def test_tasks_add_flags_beat_parsing(db_path, origin):
    code, out = run(db_path, "tasks", "add", "DM physique ~3h", "--due", "2026-12-12", "--minutes", "90")
    assert code == 0 and out["task"]["deadline"].startswith("2026-12-12") and out["action_id"]
    with session_scope(db_path) as s:
        t = s.get(Task, out["task"]["id"])
        assert t.est_minutes == 90 and t.remaining_minutes == 90 and t.title == "DM physique"


def test_tasks_add_week_sets_not_before(db_path, origin):
    code, out = run(db_path, "tasks", "add", "Dossier CAF", "--week", "2026-12-16", "--category", "admin")
    with session_scope(db_path) as s:
        t = s.get(Task, out["task"]["id"])
        assert local_date(t.not_before).isoformat() == "2026-12-14" and t.category == "admin"


def test_tasks_add_on_day_places_a_block(db_path, origin):
    from planner.services import catalog

    with session_scope(db_path) as s:
        catalog.ensure_defaults(s)  # the real app always has its energy windows
    day = (to_local(now()) + timedelta(days=2)).date()
    code, out = run(db_path, "tasks", "add", "Appeler la CAF", "--on", day.isoformat(), "--minutes", "30")
    assert code == 0, out
    with session_scope(db_path) as s:
        [b] = s.get(Task, out["task"]["id"]).blocks
        assert local_date(b.start) == day and b.state == "proposed" and b.minutes == 30


def test_tasks_add_undo(db_path, origin):
    code, out = run(db_path, "tasks", "add", "Acheter cahier", "--minutes", "15")
    _undo_last(db_path, "add_task")
    with session_scope(db_path) as s:
        assert s.get(Task, out["task"]["id"]).status == "dropped"


def test_tasks_done_undo_restores_exactly(db_path, origin, started):
    tid, b1, b2 = started
    before = _state(db_path, tid)
    code, out = run(db_path, "tasks", "done", str(tid))
    assert code == 0 and _state(db_path, tid) != before
    _undo_last(db_path, "task_done")
    assert _state(db_path, tid) == before


def test_tasks_half_undo_restores_exactly(db_path, origin, started):
    tid, b1, b2 = started
    before = _state(db_path, tid)
    run(db_path, "tasks", "half", str(tid), "--left", "75")
    _undo_last(db_path, "checkin")
    assert _state(db_path, tid) == before


def test_checkin_undo_restores_exactly(db_path, origin, started):
    tid, b1, b2 = started
    before = _state(db_path, tid)
    day = local_date(now() - timedelta(hours=1)).isoformat()
    code, out = run(db_path, "checkin", f"{b1}=missed", "--day", day)
    assert code == 0, out
    _undo_last(db_path, "checkin")
    assert _state(db_path, tid) == before


def test_memory_add_undo(db_path, origin):
    code, out = run(db_path, "memory", "add", "Prefers mornings")
    _undo_last(db_path, "memory_add")
    with session_scope(db_path) as s:
        assert s.get(MemoryFact, out["fact"]["id"]).status == "forgotten"


def test_small_writes_happen_even_at_autonomy_0(db_path, origin):
    from planner import settings

    with session_scope(db_path) as s:
        settings.set_(s, "autonomy_level", 0)
    code, out = run(db_path, "tasks", "add", "X", "--minutes", "15")
    with session_scope(db_path) as s:
        assert s.get(Task, out["task"]["id"]).status == "open"
        assert s.get(SecretaryAction, out["action_id"]).status == "done"
