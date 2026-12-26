"""Week page drag and drop + tray + quick-add, through the JSON endpoints (no browser)."""

from __future__ import annotations

from datetime import time, timedelta

from sqlalchemy import select
from test_web import client, demo_db  # noqa: F401  (fixtures)

from planner.db import session_scope
from planner.models import Block, Task
from planner.timeutil import local_dt, today, week_start

NEXT = week_start(today()) + timedelta(days=7)


def _free_spot(client, item, minutes=30):  # noqa: F811
    for d in range(7):
        day = NEXT + timedelta(days=d)
        for h in range(9, 22):
            r = client.get("/api/week/check", params={"ws": NEXT.isoformat(), "item": item, "day": day.isoformat(),
                                                      "start": f"{h:02d}:00", "minutes": minutes}).json()
            if r["ok"]:
                return day, f"{h:02d}:00"
    raise AssertionError("no free spot")


def _open_task(demo_db):  # noqa: F811
    with session_scope(demo_db) as s:
        t = s.scalars(select(Task).where(Task.status == "open", Task.category == "homework")).first()
        return t.id


def test_week_page_has_drag_targets_tray_and_quick_add(client):  # noqa: F811
    page = client.get(f"/week?ws={NEXT.isoformat()}").text
    assert 'id="board"' in page and 'data-ws="' in page and "data-date=" in page
    assert 'class="tray' in page and "Reminders" in page and "Courses" in page
    assert "week-board.js" in page and 'id="qa"' in page


def test_check_place_undo_through_the_api(client, demo_db):  # noqa: F811
    tid = _open_task(demo_db)
    item = f"task:{tid}"
    bad = client.get("/api/week/check", params={"ws": NEXT.isoformat(), "item": item, "day": NEXT.isoformat(),
                                                "start": "03:00", "minutes": 30}).json()
    assert not bad["ok"] and bad["reason"]
    day, start = _free_spot(client, item)
    r = client.post("/api/week/place", json={"ws": NEXT.isoformat(), "item": item, "day": day.isoformat(),
                                             "start": start, "minutes": 30}).json()
    assert r["ok"] and r["state"] == "proposed"
    with session_scope(demo_db) as s:
        assert s.get(Block, r["block_id"]).pinned
    assert client.post("/api/week/unplace", json={"block_id": r["block_id"]}).json()["ok"]
    with session_scope(demo_db) as s:
        assert s.get(Block, r["block_id"]) is None


def test_moving_an_approved_block_asks_first(client, demo_db):  # noqa: F811
    with session_scope(demo_db) as s:
        tid = _open_task(demo_db)
        b = Block(task_id=tid, start=local_dt(NEXT, time(6, 0)), end=local_dt(NEXT, time(6, 30)), state="approved",
                  kind="homework", title="x")
        s.add(b)
        s.flush()
        bid, old = b.id, b.start
    day, start = _free_spot(client, f"block:{bid}")
    body = {"ws": NEXT.isoformat(), "item": f"block:{bid}", "day": day.isoformat(), "start": start, "minutes": 30}
    r = client.post("/api/week/place", json=body).json()
    assert not r["ok"] and r["needs_confirm"]
    with session_scope(demo_db) as s:
        assert s.get(Block, bid).start == old
    r = client.post("/api/week/place", json={**body, "confirmed": True}).json()
    assert r["ok"] and r["state"] == "approved"


def test_quick_add_and_tray_add(client, demo_db):  # noqa: F811
    tid = _open_task(demo_db)
    day, start = _free_spot(client, f"task:{tid}", 15)
    r = client.post("/api/week/quick-add", json={"ws": NEXT.isoformat(), "title": "Email the prof", "category": "admin",
                                                 "minutes": None, "day": day.isoformat(), "start": start}).json()
    assert r["ok"], r
    r = client.post("/api/week/tray-add", json={"ws": NEXT.isoformat(), "section": "reminders", "title": "Buy lab coat",
                                                "minutes": None, "priority": 2}).json()
    assert r["ok"]
    est = client.get("/api/estimate", params={"title": "Reply to email", "category": "admin"}).json()
    assert est == {"minutes": 15, "source": "heuristic"}
