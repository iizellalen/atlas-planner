"""Addendum 3 B3: Resources, read-only, from its automatic backup resources-latest.json (test files only)."""

from __future__ import annotations

import hashlib
import json
from datetime import time, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from planner import settings
from planner.jobs import messages
from planner.models import Block, SecretaryAction, Task
from planner.secretary import actions
from planner.services import desk, resources
from planner.timeutil import local_dt, now, today, week_start

SECTIONS = [{"id": "inbox", "name": "Inbox", "icon": "📥", "parent": None},
            {"id": "s_math", "name": "Mathematics", "icon": "📐", "parent": None},
            {"id": "s_la", "name": "Linear Algebra", "icon": "📁", "parent": "s_math"},
            {"id": "s_cs", "name": "Computer Science", "icon": "💻", "parent": None}]
ITEMS = [{"id": "i1", "title": "Diagonalisation explained", "url": "https://youtu.be/x", "section": "s_la", "type": "video",
          "status": "todo", "tags": ["watch", "linear-algebra"], "notes": "secret notes"},
         {"id": "i2", "title": "Spring week Jane Street", "url": "https://js.com", "section": "s_cs", "type": "other",
          "status": "todo", "tags": ["apply"]},
         {"id": "i3", "title": "Big-O cheatsheet", "url": "", "section": "s_cs", "type": "article", "status": "doing",
          "tags": ["algorithms"]},
         {"id": "ex", "title": "Starter example", "url": "", "section": "inbox", "status": "todo", "tags": ["watch"],
          "example": True}]


def _write(path, items=ITEMS, age=timedelta(hours=2)):
    at = (now() - age).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    path.write_text(json.dumps({"app": "resources", "version": 1, "exportedAt": at, "sections": SECTIONS, "items": items,
                                "files": [{"id": "f1", "mime": "application/pdf", "data": "!!not-base64!!"}]}))
    return path


@pytest.fixture()
def rfile(tmp_path, monkeypatch):
    p = _write(tmp_path / "resources-latest.json")
    monkeypatch.setenv("RESOURCES_BACKUP_FILE", str(p))
    return p


def test_reads_items_never_files_and_never_writes(rfile, session):
    before = hashlib.sha256(rfile.read_bytes()).hexdigest()
    assert "3 item(s), 2 new proposal(s)" in resources.sync(session)
    assert hashlib.sha256(rfile.read_bytes()).hexdigest() == before
    snap = resources.snapshot(session)
    assert {i["id"] for i in snap["items"]} == {"i1", "i2", "i3"}  # the starter example is skipped
    assert "files" not in snap and "secret notes" not in json.dumps(snap)  # uploads and notes are not kept


def test_action_tags_become_proposals(rfile, session):
    settings.set_(session, "autonomy_level", 2)
    settings.set_(session, "auto_rules", list(actions.AUTO_RULES))
    resources.sync(session)
    props = {a.payload["source_ref"]: a for a in actions.pending(session)}
    assert set(props) == {"i1", "i2"} and session.query(Task).count() == 0  # always your call
    assert "From Resources (Linear Algebra): watch" in props["i1"].title
    actions.approve(session, props["i1"].id)
    t = session.scalars(select(Task)).one()
    assert (t.title, t.category, t.subject, t.source) == ("Watch: Diagonalisation explained", "homework", "Maths",
                                                          "resources")  # subsection -> its top section's category
    assert "youtu.be" in t.tiny_step
    _write(rfile, [dict(ITEMS[1], status="done")])  # applied in Resources before you decided
    resources.sync(session)
    assert session.scalars(select(SecretaryAction).where(SecretaryAction.dedupe_key == "resource:i2")).one().status == "rejected"
    assert resources.sync(session).endswith("0 new proposal(s)")


def test_half_written_keeps_the_last_good_data_missing_is_red(rfile, session):
    resources.sync(session)
    rfile.write_text('{"app": "resources", "version": 1, "exportedAt": "2026-')  # mid-write
    assert "not ready" in resources.sync(session)
    assert len(resources.snapshot(session)["items"]) == 3
    assert ("Resources", True, "") in desk.sources(session)  # not an error
    rfile.unlink()
    assert "❌" in resources.sync(session)
    assert ("Resources", False, "file not found") in desk.sources(session)
    assert len(resources.snapshot(session)["items"]) == 3


def test_old_data_is_a_warning_not_an_error(rfile, session):
    _write(rfile, age=timedelta(days=5))
    resources.sync(session)
    [(_name, ok, detail)] = [x for x in desk.sources(session) if x[0] == "Resources"]
    assert ok is None and "5 d old" in detail


def test_resource_of_the_day_in_the_evening(rfile, session):
    resources.sync(session)
    t = Task(title="Algo practice", category="project")
    session.add(t)
    session.flush()
    st = local_dt(week_start(today()), time(10, 0))
    session.add(Block(task_id=t.id, start=st, end=st + timedelta(hours=2), state="approved", title=t.title))
    session.flush()
    text = messages.night_debrief(session, today()).text
    assert "📚 Resource of the day (Computer Science): Big-O cheatsheet" in text  # "doing" first, from your project week


def test_more_page_shows_the_data_age(rfile, db_path):
    from planner.web.app import create_app

    c = TestClient(create_app(), base_url="http://localhost", client=("127.0.0.1", 5000))
    assert "3 item(s)" in c.post("/apps/resources", data={"read": "1"}).text
    page = c.get("/more").text
    assert "Resources" in page and "d old)" in page
