"""Addendum 3 B1: NextUp, read-only. A small NextUp-shaped database built in the test, never the real one."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from planner import settings
from planner.ingest.nextup import NextUpError, read
from planner.models import Block, Event, SecretaryAction, Task
from planner.secretary import actions
from planner.services import desk, nextup, planning
from planner.timeutil import now, to_local, today

SCHEMA = """
CREATE TABLE groups (id TEXT PRIMARY KEY, name TEXT NOT NULL, color TEXT, position INTEGER, created_at TEXT,
                     updated_at TEXT, deleted_at TEXT);
CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, notes TEXT DEFAULT '', group_id TEXT, priority INTEGER,
                    energy INTEGER, estimate_minutes INTEGER, due_date TEXT, due_time TEXT, created_at TEXT, updated_at TEXT,
                    completed_at TEXT, deleted_at TEXT);
CREATE TABLE events (id TEXT PRIMARY KEY, title TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL, all_day INTEGER,
                     source TEXT, external_id TEXT, created_at TEXT, updated_at TEXT, deleted_at TEXT);
CREATE TABLE planned_blocks (id TEXT PRIMARY KEY, task_id TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL, created_at TEXT);
"""
D2 = (today() + timedelta(days=2)).isoformat()
D3 = (today() + timedelta(days=3)).isoformat()


def _db(path):
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    con.executemany("INSERT INTO groups (id, name) VALUES (?, ?)", [("g1", "University"), ("g2", "Administrative")])
    con.executemany("INSERT INTO tasks (id, title, group_id, priority, estimate_minutes, due_date, due_time, completed_at, "
                    "deleted_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [("t1", "DM Physique", "g1", 3, 90, D3, "18:00", None, None),
                     ("t2", "Appeler la CAF", "g2", 2, 15, None, None, None, None),
                     ("t3", "Old thing", None, 1, 30, None, None, "2026-11-01T10:00", None),
                     ("t4", "Deleted", None, 2, 30, None, None, None, "2026-11-01T10:00")])
    con.execute("INSERT INTO events (id, title, start, end, all_day) VALUES ('e1', 'Dentiste', ?, ?, 0)",
                (f"{D2}T14:00", f"{D2}T15:00"))
    con.commit()
    con.close()
    return path


@pytest.fixture()
def nx(tmp_path, monkeypatch):
    (tmp_path / "Application Support").mkdir()
    p = _db(tmp_path / "Application Support" / "tasks.db")  # the real path has a space
    monkeypatch.setenv("NEXTUP_DB_PATH", str(p))
    return p


def _sql(path, q, *args):
    con = sqlite3.connect(path)
    con.execute(q, args)
    con.commit()
    con.close()


def test_read_is_read_only_and_fails_softly(nx, tmp_path, session):
    before = hashlib.sha256(nx.read_bytes()).hexdigest()
    data = read(nx)
    assert {t["id"] for t in data["tasks"]} == {"t1", "t2", "t3", "t4"} and data["groups"]["g1"] == "University"
    nextup.sync(session)
    assert hashlib.sha256(nx.read_bytes()).hexdigest() == before  # never written to
    with pytest.raises(NextUpError):
        read(tmp_path / "missing.db")
    old = tmp_path / "old.db"
    sqlite3.connect(old).execute("CREATE TABLE tasks (id TEXT)").connection.close()  # schema changed
    assert "❌" in nextup.sync(session, read(nx) | {"tasks": [{"id": "x"}]})  # odd rows -> ❌, no crash
    with pytest.raises(NextUpError):
        read(old)


def test_missing_file_shows_on_the_desk(session, tmp_path, monkeypatch):
    monkeypatch.setenv("NEXTUP_DB_PATH", str(tmp_path / "nope.db"))
    assert "❌" in nextup.sync(session)
    assert ("NextUp", False, "file not found") in desk.sources(session)


def test_open_tasks_become_proposals_once(nx, session):
    settings.set_(session, "autonomy_level", 2)
    settings.set_(session, "auto_rules", list(actions.AUTO_RULES))  # still a proposal: you choose what Atlas plans
    assert "2 new" in nextup.sync(session)
    props = {a.payload["source_ref"]: a for a in actions.pending(session)}
    assert set(props) == {"t1", "t2"} and session.query(Task).count() == 0
    assert "University" in props["t1"].title and "plan it?" in props["t1"].title
    assert "0 new" in nextup.sync(session)  # no duplicates
    assert actions.approve(session, props["t1"].id)
    actions.reject(session, props["t2"].id)
    t = session.scalars(select(Task)).one()
    assert (t.title, t.category, t.base_priority, t.est_minutes, t.source, t.source_ref) == \
        ("DM Physique", "homework", 3, 90, "nextup", "t1")
    assert to_local(t.deadline).strftime("%H:%M") == "18:00"
    nextup.sync(session)
    assert not actions.pending(session)  # a No stays a No


def test_ticked_in_nextup_marks_done_with_undo(nx, session):
    nextup.sync(session)
    a = next(x for x in actions.pending(session) if x.payload["source_ref"] == "t1")
    actions.approve(session, a.id)
    _sql(nx, "UPDATE tasks SET completed_at = '2026-11-29T12:00' WHERE id IN ('t1', 't2')")
    assert "1 done" in nextup.sync(session)
    t = session.scalars(select(Task)).one()
    assert t.status == "done"  # level 1 (default): done by itself, logged
    caf = session.scalars(select(SecretaryAction).where(SecretaryAction.dedupe_key == "nextup:t2")).one()
    assert caf.status == "rejected"  # ticked there before you decided: the proposal goes away
    done = session.scalars(select(SecretaryAction).where(SecretaryAction.kind == "nextup_done")).one()
    assert done in desk.did_by_itself(session, now())
    actions.undo(session, done.id)
    assert t.status == "open" and t.done_at is None


def test_events_are_busy_and_follow_deletes(nx, session):
    nextup.sync(session)
    ev = session.scalars(select(Event).where(Event.source == "nextup")).one()
    assert ev.title == "Dentiste" and ev.status == "active" and to_local(ev.start).strftime("%H:%M") == "14:00"
    assert ev in planning.fixed_events(session, ev.start, ev.end) and planning.event_kind(ev) == "personal"
    _sql(nx, "UPDATE events SET deleted_at = 'x' WHERE id = 'e1'")
    nextup.sync(session)
    assert ev.status == "cancelled"


def test_planned_twice_warns_on_the_desk(nx, session):
    nextup.sync(session)
    actions.approve(session, next(x for x in actions.pending(session) if x.payload["source_ref"] == "t1").id)
    t = session.scalars(select(Task)).one()
    start = (now() + timedelta(days=1)).replace(microsecond=0)
    session.add(Block(task_id=t.id, start=start, end=start + timedelta(hours=1), state="approved", title=t.title))
    _sql(nx, "INSERT INTO planned_blocks (id, task_id, start, end) VALUES ('b1', 't1', ?, ?)", f"{D3}T08:00", f"{D3}T09:00")
    nextup.sync(session)
    [c] = desk.needs_me(session, now())["clashes"]
    assert "DM Physique" in c and "NextUp" in c
    settings.set_(session, "nextup_enabled", False)
    assert desk.needs_me(session, now())["clashes"] == []


def test_more_page_switch_and_read_now(nx, db_path):
    from planner.web.app import create_app

    c = TestClient(create_app(), base_url="http://localhost", client=("127.0.0.1", 5000))
    assert "NextUp" in c.get("/more").text and "not read yet" in c.get("/more").text
    assert "2 new" in c.post("/apps/nextup", data={"read": "1"}).text
    assert "last read" in c.get("/more").text
    c.post("/apps/nextup", data={})
    assert 'name="on" value="1" checked' not in c.get("/more").text
    assert c.post("/apps/unknown", data={"on": "1"}).status_code == 200  # ignored, back to More
