"""Step 5: Claude writes the week (`atlas week propose`), the planner checks every block."""

from __future__ import annotations

import contextlib
import io
import json
from datetime import date, timedelta

import pytest
from conftest import at

from planner import cli, settings
from planner.db import session_scope
from planner.models import Block, Event, Task, ThinkRun
from planner.services import catalog, weekplan

WS = date(2026, 12, 14)  # next Monday
NOW = at(date(2026, 12, 13), "18:35")  # the Sunday run


@pytest.fixture()
def s(session):
    catalog.ensure_defaults(session)
    session.add(Event(source="ade", uid="c1", title="Maths CM", kind="CM", start=at(WS, "10:00"), end=at(WS, "12:00"),
                      is_fixed=True))
    return session


def task(s, title="DM Physique", minutes=180, status="open", category="homework"):
    t = Task(title=title, category=category, est_minutes=minutes, remaining_minutes=minutes, status=status)
    s.add(t)
    s.flush()
    return t


def blk(tid, day, a, b, why="deadline Fri"):
    return {"task_id": tid, "start": f"{day.isoformat()}T{a}", "end": f"{day.isoformat()}T{b}", "why": why}


def test_propose_places_valid_blocks_pinned_proposed(s):
    t = task(s)
    out = weekplan.propose(s, {"week": WS.isoformat(), "replace": True,
                               "blocks": [blk(t.id, WS, "18:00", "19:30"), blk(t.id, WS + timedelta(days=1), "18:00", "19:00")]},
                           NOW)
    assert out["ok"] and len(out["placed"]) == 2 and out["rejected"] == []
    bs = s.query(Block).filter_by(task_id=t.id).all()
    assert all(b.state == "proposed" and b.pinned and b.locked and b.energy == "claude" for b in bs)
    assert bs[0].why == "deadline Fri"


def test_propose_new_task(s):
    out = weekplan.propose(s, {"week": WS.isoformat(), "blocks": [
        {"new_task": {"title": "Appeler la CAF", "category": "admin", "minutes": 30}, "start": f"{WS}T17:00",
         "end": f"{WS}T17:30", "why": "admin before Wed"}]}, NOW)
    assert out["ok"] and s.query(Task).filter_by(title="Appeler la CAF").one().est_minutes == 30


def test_propose_rejects_clash_with_class_with_reason(s):
    t = task(s)
    out = weekplan.propose(s, {"week": WS.isoformat(), "blocks": [blk(t.id, WS, "11:00", "12:00")]}, NOW)
    assert out["placed"] == [] and out["rejected"][0]["index"] == 0
    assert "Overlaps a fixed event: Maths CM" in out["rejected"][0]["reason"]


def test_propose_rejects_self_overlap_and_closed_task(s):
    t = task(s)
    done = task(s, "Old", status="done")
    out = weekplan.propose(s, {"week": WS.isoformat(), "blocks": [
        blk(t.id, WS, "18:00", "19:00"), blk(t.id, WS, "18:30", "19:30"), blk(done.id, WS, "20:00", "21:00"),
        blk(9999, WS, "21:00", "21:30")]}, NOW)
    reasons = {r["index"]: r["reason"] for r in out["rejected"]}
    assert len(out["placed"]) == 1 and "Overlaps another block" in reasons[1]
    assert reasons[2] == f"Task {done.id} is not open" and "No task 9999" in reasons[3]


def test_propose_rejects_past_outside_week_and_too_many_minutes(s):
    t = task(s, minutes=60)
    out = weekplan.propose(s, {"week": WS.isoformat(), "blocks": [
        blk(t.id, WS - timedelta(days=2), "18:00", "19:00"),
        blk(t.id, WS + timedelta(days=8), "18:00", "19:00"),
        blk(t.id, WS, "18:00", "19:00"), blk(t.id, WS + timedelta(days=1), "18:00", "19:00")]}, NOW)
    reasons = [r["reason"] for r in out["rejected"]]
    assert "passed" in reasons[0] and "not in the week" in reasons[1] and "only 0 min left" in reasons[2]


def test_propose_respects_daily_cap(s):
    settings.set_(s, "daily_cap_min", {str(i): 120 for i in range(7)})
    t = task(s, minutes=600)
    out = weekplan.propose(s, {"week": WS.isoformat(), "blocks": [
        blk(t.id, WS, "13:00", "14:30"), blk(t.id, WS, "18:00", "19:00")]}, NOW)
    assert len(out["placed"]) == 1 and "cap" in out["rejected"][0]["reason"]


def test_two_rounds_max(s):
    t = task(s, minutes=600)
    weekplan.propose(s, {"week": WS.isoformat(), "replace": True, "blocks": [blk(t.id, WS, "18:00", "19:00")]}, NOW)
    weekplan.propose(s, {"week": WS.isoformat(), "blocks": [blk(t.id, WS, "19:30", "20:00")]}, NOW)
    weekplan.propose(s, {"week": WS.isoformat(), "blocks": [blk(t.id, WS, "20:30", "21:00")]}, NOW)
    with pytest.raises(ValueError, match="Two fix rounds"):
        weekplan.propose(s, {"week": WS.isoformat(), "blocks": [blk(t.id, WS, "21:30", "22:00")]}, NOW)


def test_replace_keeps_approved_and_hand_placed(s):
    settings.set_(s, "daily_cap_min", {str(i): 600 for i in range(7)})
    t = task(s, minutes=600)
    mine = Block(task_id=t.id, start=at(WS, "08:00"), end=at(WS, "09:00"), state="approved", title="x")
    hand = Block(task_id=t.id, start=at(WS, "13:00"), end=at(WS, "14:00"), state="proposed", locked=True, pinned=True,
                 energy="pinned", title="x")
    algo = Block(task_id=t.id, start=at(WS, "15:00"), end=at(WS, "16:00"), state="proposed", title="x")
    s.add_all([mine, hand, algo])
    s.flush()
    weekplan.propose(s, {"week": WS.isoformat(), "replace": True, "blocks": [blk(t.id, WS, "18:00", "19:00")]}, NOW)
    weekplan.propose(s, {"week": WS.isoformat(), "replace": True, "blocks": [blk(t.id, WS, "20:00", "21:00")]}, NOW)
    left = sorted((b.start, b.energy) for b in s.query(Block).filter(Block.state != "dropped"))
    assert [e for _, e in left] == ["", "pinned", "claude"]  # approved, hand-placed, Claude's latest; algo + old Claude gone


def test_nothing_is_approved(s):
    t = task(s)
    weekplan.propose(s, {"week": WS.isoformat(), "blocks": [blk(t.id, WS, "18:00", "19:00")]}, NOW)
    assert s.query(Block).filter_by(state="approved").count() == 0


def test_algorithm_diff_rolls_back(s):
    t = task(s, "Révision maths", minutes=240, category="revision")
    weekplan.propose(s, {"week": WS.isoformat(), "replace": True, "blocks": [blk(t.id, WS, "18:00", "19:00")]}, NOW)
    s.commit()
    before = sorted((b.id, b.start) for b in s.query(Block))
    tasks_before = s.query(Task).count()
    lines = weekplan.algorithm_diff(s, WS, NOW)
    assert 1 <= len(lines) <= 5 and all(isinstance(x, str) for x in lines)
    assert sorted((b.id, b.start) for b in s.query(Block)) == before and s.query(Task).count() == tasks_before


def test_cli_week_propose_json(db_path):
    with session_scope(db_path) as s:
        catalog.ensure_defaults(s)
        tid = task(s, minutes=600).id
    future = date.today() + timedelta(days=7 - date.today().weekday() + 1)  # next week's Tuesday
    payload = {"week": future.isoformat(), "replace": True, "blocks": [blk(tid, future, "18:00", "19:00")]}
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cli.main(["--db", str(db_path), "week", "propose", "--json", json.dumps(payload)])
    out = json.loads(buf.getvalue())
    assert code == 0 and len(out["placed"]) == 1, out


def test_weekly_run_failure_falls_back_to_algorithm(s):
    t = task(s, "Révision maths", minutes=240, category="revision")
    run = ThinkRun(kind="weekly", status="limited", ok=False, started_at=NOW)
    s.add(run)
    s.flush()
    weekplan.after_weekly_run(s, run, NOW)
    assert s.query(Block).filter_by(state="proposed").count() > 0
    assert any("Algorithm's week" in x for x in run.answer.get("week_diff", []))
    assert t.id


def test_weekly_run_ok_gets_python_diff(s):
    t = task(s, "Révision maths", minutes=240, category="revision")
    weekplan.propose(s, {"week": WS.isoformat(), "replace": True, "blocks": [blk(t.id, WS, "18:00", "19:00")]}, NOW)
    run = ThinkRun(kind="weekly", status="ok", ok=True, started_at=NOW, answer={"summary": ["x"], "week_diff": []})
    s.add(run)
    s.flush()
    weekplan.after_weekly_run(s, run, NOW)
    assert run.answer["week_diff"] and "Algorithm's week" not in " ".join(run.answer["week_diff"])
