"""Addendum 3 Step C: flight finder (read-only, trips as proposals), the Apollo stub, side-project slots
matched to GitHub repos, the My apps page. Test files only."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from planner import settings
from planner.jobs import runner
from planner.models import Block, Event, Outbox
from planner.secretary import actions
from planner.services import coding, desk, flights
from planner.timeutil import local_dt, today

DEP = datetime.combine(today() + timedelta(days=10), time(6, 0))  # Flight finder: naive local time
RET = datetime.combine(today() + timedelta(days=13), time(18, 30))


def _journey(dep, ret, booked=True):
    sl = lambda o, d, t: {"origin": o, "destination": d, "dep_local": t.isoformat(),
                          "arr_local": (t + timedelta(hours=2)).isoformat(), "duration_min": 120}
    return {"name": "Lyon ⇄ Lisbon", "offers": [{"offer_id": "o1", "slices": [sl("LYS", "LIS", dep), sl("LIS", "LYS", ret)]}],
            "legs": [{"i": 0, "side": "a", "role": "dep", "at": dep.isoformat(), "outbound": True,
                      "option": {"mode": "transit", "minutes": 45}}],
            "segments": {"o1:0": {"status": "purchased"}} if booked else {}}


@pytest.fixture()
def ff(tmp_path, monkeypatch):
    p = tmp_path / "flightfinder.sqlite"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE saved_itineraries(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, payload TEXT, created TEXT, updated TEXT)")
    past = datetime.combine(today() - timedelta(days=20), time(9, 0))
    for name, j in (("booked", _journey(DEP, RET)), ("comparing", _journey(DEP, RET, booked=False)),
                    ("old", _journey(past, past + timedelta(days=2))), ("broken", None)):
        con.execute("INSERT INTO saved_itineraries(name, payload) VALUES (?, ?)", (name, "{oops" if j is None else json.dumps(j)))
    con.commit()
    con.close()
    monkeypatch.setenv("FLIGHTS_DB_PATH", str(p))
    return p


def test_a_booked_trip_is_a_proposal_with_undo(ff, session):
    settings.set_(session, "autonomy_level", 2)
    settings.set_(session, "auto_rules", list(actions.AUTO_RULES))  # still asked: it creates time and alerts
    before = hashlib.sha256(ff.read_bytes()).hexdigest()
    assert "1 booked trip(s) ahead, 1 new" in flights.sync(session)
    assert hashlib.sha256(ff.read_bytes()).hexdigest() == before  # never written to
    [a] = actions.pending(session)
    assert a.kind == "trip" and "LYS→LIS" in a.title and "travel mode" in a.title
    assert settings.get(session, "travel_days") == [] and not session.query(Event).count()
    assert "0 new" in flights.sync(session)  # no duplicate

    settings.set_(session, "travel_days", [(today() + timedelta(days=11)).isoformat()])  # one you had already
    assert actions.approve(session, a.id)
    assert len(settings.get(session, "travel_days")) == 4  # 4 trip days, one already there
    out = session.scalars(select(Event).where(Event.source == "flight").order_by(Event.start)).all()
    assert [e.title for e in out] == ["✈️ LYS→LIS", "✈️ LIS→LYS"] and out[0].start == local_dt(DEP.date(), DEP.time())
    assert flights.leave_minutes(out[0]) == 45 + 120 and flights.leave_minutes(out[1]) == 120  # no ground leg known

    actions.undo(session, a.id)
    assert settings.get(session, "travel_days") == [(today() + timedelta(days=11)).isoformat()]  # yours stays
    assert not session.query(Event).filter_by(source="flight").count()


def test_leave_by_alert_even_in_quiet_hours(ff, session):
    flights.sync(session)
    actions.approve(session, actions.pending(session)[0].id)
    start = local_dt(DEP.date(), DEP.time())  # 06:00 -> leave 03:10 (45 min transit + 2 h at the airport + 5)
    runner.run_notifications(session, start - timedelta(minutes=180), dry_run=True)
    msg = session.scalars(select(Outbox).where(Outbox.kind == "leave")).one()
    assert msg.text.startswith("🚶 Leave by 03:10 for ✈️ LYS→LIS")


def test_missing_file_is_red_on_the_desk(session, tmp_path, monkeypatch):
    monkeypatch.setenv("FLIGHTS_DB_PATH", str(tmp_path / "nope.sqlite"))
    assert "❌" in flights.sync(session)
    assert ("Flight finder", False, "file not found") in desk.sources(session)


def test_side_project_slot_matches_its_repo():
    b = Block(title="Car City", kind="backlog")
    assert coding.is_code_block(b, ["someone/car-city"]) and coding.is_code_block(b, ["me/CarCity"])
    assert not coding.is_code_block(Block(title="Maths DM", kind="task"), ["someone/car-city"])


def test_atlas_stub_and_my_apps_page(ff, db_path, session):
    assert desk.needs_me(session, datetime.now().astimezone())["atlas"] == []
    from planner.web.app import create_app

    c = TestClient(create_app(), base_url="http://localhost", client=("127.0.0.1", 5000))
    c.post("/apps/flights", data={"read": "1"})
    page = c.get("/apps").text
    for name in ("NextUp", "Garmin", "Resources", "Flight finder", "Apollo"):
        assert name in page
    assert "This week: 1 trip proposal(s)" in page and "Off: set <code>NEXTUP_DB_PATH</code>" in page
    assert c.post("/apps/flights", data={}, headers={"referer": "http://localhost/apps"}).url.path == "/apps"
