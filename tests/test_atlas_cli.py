"""`atlas` subcommands (Addendum 4) on demo data: tasks, week, replan, courses, exams, checkin."""

from __future__ import annotations

import json
import subprocess
from datetime import date, time, timedelta

import pytest
from sqlalchemy import select

from planner import cli, config
from planner.db import session_scope
from planner.models import Block, Course, Exam, SecretaryAction, Task, Topic
from planner.services import demo, planning
from planner.timeutil import local_date, local_dt, today, week_start


@pytest.fixture()
def dbp(db_path, monkeypatch):
    monkeypatch.setattr(config, "current_mode", lambda: "demo")
    with session_scope(db_path) as s:
        demo.load_demo(s)
    return str(db_path)


def run(dbp, capsys, *argv) -> tuple[int, dict]:
    code = cli.main(["--db", dbp, *argv])
    return code, json.loads(capsys.readouterr().out)


def _past_block(dbp, title="Révision maths") -> tuple[int, int, date]:
    """An approved block yesterday 10:00–11:00 with its own task (deterministic, whatever the clock)."""
    d = today() - timedelta(days=1)
    with session_scope(dbp) as s:
        t = Task(title=title, category="revision", est_minutes=120, remaining_minutes=120)
        s.add(t)
        s.flush()
        b = Block(task_id=t.id, start=local_dt(d, time(10)), end=local_dt(d, time(11)), state="approved",
                  kind="revision", title=title)
        s.add(b)
        s.flush()
        return t.id, b.id, d


def test_parse_when():
    mon = date(2026, 11, 30)
    assert cli.parse_when("thu", mon) == (date(2026, 12, 3), None)
    assert cli.parse_when("jeudi 18h30", mon) == (date(2026, 12, 3), time(18, 30))
    assert cli.parse_when("tomorrow 9:00", mon) == (date(2026, 12, 1), time(9))
    assert cli.parse_when("2026-12-05 08:05", mon) == (date(2026, 12, 5), time(8, 5))
    assert cli.parse_when("monday 18h", mon) == (mon, time(18))
    for bad in ("someday", "18:00", "thu 25:00"):
        with pytest.raises(ValueError):
            cli.parse_when(bad, mon)


@pytest.mark.parametrize("cmd", [["week", "show", "--json"], ["--json", "week", "--next"], ["tasks", "list"],
                                 ["exams", "list"], ["courses", "list"], ["checkin"], ["replan"], ["tasks"]])
def test_read_commands(dbp, capsys, cmd):
    code, out = run(dbp, capsys, *cmd)
    assert code == 0 and isinstance(out, dict)


def test_replan_writes_nothing(dbp, capsys):
    with session_scope(dbp) as s:
        before = sorted((b.id, b.start, b.state) for b in s.scalars(select(Block)))
    code, out = run(dbp, capsys, "replan")
    assert code == 0 and "changes" in out and out["approve_in_app"].startswith("/checkin/replan")
    with session_scope(dbp) as s:
        assert sorted((b.id, b.start, b.state) for b in s.scalars(select(Block))) == before


def test_move_proposed_block_to_a_day(dbp, capsys):
    ws = week_start(today()) + timedelta(days=7)
    with session_scope(dbp) as s:
        planning.generate_proposal(s, ws)
        b = next(b for b in planning.week_blocks(s, ws) if b.state == "proposed" and b.task.status == "open")
        bid, tid = b.id, b.task_id
    sat = ws + timedelta(days=5)
    code, out = run(dbp, capsys, "tasks", "move", str(tid), sat.isoformat(), "--block", str(bid))
    assert code == 0, out
    assert out["proposed"] is False and out["moved"]["id"] == bid
    with session_scope(dbp) as s:
        b = s.get(Block, bid)
        assert local_date(b.start) == sat and b.state == "proposed" and b.pinned


def test_move_approved_block_is_only_a_proposal(dbp, capsys):
    ws = week_start(today()) + timedelta(days=7)
    with session_scope(dbp) as s:
        planning.generate_proposal(s, ws)
        planning.approve_week(s, ws)
        b = planning.week_blocks(s, ws)[0]
        bid, tid, before = b.id, b.task_id, b.start
    code, out = run(dbp, capsys, "tasks", "move", str(tid), (ws + timedelta(days=5)).isoformat(), "--block", str(bid))
    assert code == 0, out
    assert out["proposed"] is True
    with session_scope(dbp) as s:
        assert s.get(Block, bid).start == before
        assert s.get(SecretaryAction, out["proposal_id"]).kind == "move_block"


def test_half_then_done(dbp, capsys):
    tid, bid, _ = _past_block(dbp)
    code, out = run(dbp, capsys, "tasks", "half", str(tid), "--left", "75")
    assert code == 0 and out["task"]["status"] == "open"
    with session_scope(dbp) as s:
        assert s.get(Block, bid).result == "half" and s.get(Task, tid).remaining_minutes > 0
    code, out = run(dbp, capsys, "tasks", "done", str(tid))  # no started block left: closes the task
    assert code == 0 and out["task"]["status"] == "done"
    assert run(dbp, capsys, "tasks", "done", str(tid))[0] == 1  # already done


def test_half_needs_a_started_block(dbp, capsys):
    _, out = run(dbp, capsys, "tasks", "add", "Lire chapitre 3 ~1h")
    code, out = run(dbp, capsys, "tasks", "half", str(out["task"]["id"]))
    assert code == 1 and "started" in out["error"]


def test_delete_needs_yes_and_only_drops(dbp, capsys):
    _, out = run(dbp, capsys, "tasks", "add", "Ranger le bureau ~30min")
    tid = str(out["task"]["id"])
    code, out = run(dbp, capsys, "tasks", "delete", tid)
    assert code == 1 and "--yes" in out["error"]
    code, out = run(dbp, capsys, "tasks", "delete", tid, "--yes")
    assert code == 0 and out["dropped"]["status"] == "dropped"
    with session_scope(dbp) as s:
        assert s.get(Task, int(tid)) is not None  # still in the database (history)


def test_courses_add(dbp, capsys):
    code, out = run(dbp, capsys, "courses", "add", "Coursera Financial Markets", "--length", "3h", "--weekly", "1h30",
                    "--link", "https://example.org/fm")
    assert code == 0 and out["course"]["total_minutes"] == 180 and out["course"]["weekly_minutes"] == 90
    code, out = run(dbp, capsys, "courses", "add", "LeetCode", "--open-ended", "--weekly", "2h")
    assert code == 0 and out["course"]["open_ended"] and out["course"]["modules"] == 0
    assert run(dbp, capsys, "courses", "add", "No length")[0] == 1
    with session_scope(dbp) as s:
        assert s.scalars(select(Course).where(Course.name == "Coursera Financial Markets")).one().link


def test_exams_confirm_topic(dbp, capsys):
    with session_scope(dbp) as s:
        ex = s.scalars(select(Exam).where(Exam.status == "confirmed")).first()
        tp = Topic(exam_id=ex.id, name="Intégrales", status="proposed", rated=False, source="email")
        s.add(tp)
        s.flush()
        tid = tp.id
    code, out = run(dbp, capsys, "exams", "confirm-topic", str(tid), "2")
    assert code == 0 and out["topic"]["status"] == "kept" and out["topic"]["confidence"] == 2 and out["topic"]["ready"]


def test_checkin_list_and_mark(dbp, capsys):
    _, bid, d = _past_block(dbp)
    code, out = run(dbp, capsys, "checkin", "--day", d.isoformat())
    assert code == 0 and bid in [b["id"] for b in out["pending"]]
    assert run(dbp, capsys, "checkin", "--day", d.isoformat(), f"{bid}=meh")[0] == 1
    code, out = run(dbp, capsys, "checkin", "--day", d.isoformat(), f"{bid}=half:75")
    assert code == 0 and out["summary"]
    with session_scope(dbp) as s:
        b = s.get(Block, bid)
        assert b.result == "half" and b.fraction_left == 0.75 and b.task.status == "open"  # half = not done


def test_bin_atlas_wrapper_runs_from_anywhere(tmp_path):
    out = subprocess.run([str(config.ROOT / "bin" / "atlas"), "--help"], cwd=tmp_path, capture_output=True, text=True)
    assert out.returncode == 0 and "tasks move" in out.stdout


def test_settings_show_set_cap_and_set_meal(dbp, capsys):
    code, out = run(dbp, capsys, "settings")
    assert code == 0 and "energy_windows" in out and "Sat" in out["daily_cap_min"]
    code, out = run(dbp, capsys, "settings", "set-cap", "Sat,Sun", "540")
    assert code == 0 and out["daily_cap_min"]["Sat"] == 540 and out["daily_cap_min"]["Sun"] == 540
    code, out = run(dbp, capsys, "settings", "set-meal", "Lunch + rest", "14:00", "15:30", "Sat,Sun")
    assert code == 0 and "Lunch + rest 14:00–15:30 on Sat,Sun" in out["meals"]
    code, out = run(dbp, capsys, "settings", "set-meal", "Lunch + rest", "14:00", "15:00", "Sat")  # replaces it
    assert [m for m in out["meals"] if m.startswith("Lunch + rest")] == ["Lunch + rest 14:00–15:00 on Sat"]
    assert run(dbp, capsys, "settings", "set-cap", "Funday", "60")[0] == 1
    assert run(dbp, capsys, "settings", "set-meal", "X", "15:00", "14:00", "Sat")[0] == 1


def test_settings_set_window_replaces_overlapping_windows(dbp, capsys):
    code, out = run(dbp, capsys, "settings", "set-window", "Sat,Sun", "18:00", "23:00", "--level", "medium")
    assert code == 0
    sat = [w for w in out["energy_windows"] if w.startswith("Sat")]
    assert "Sat 18:00–23:00 medium" in sat
    assert not any(w.startswith("Sat") and w != "Sat 18:00–23:00 medium" and w.split()[1] > "18:00" for w in sat)
    assert run(dbp, capsys, "settings", "set-window", "Sat", "23:00", "18:00")[0] == 1
    assert run(dbp, capsys, "settings", "set-window", "Sat", "18:00", "19:00", "--level", "huge")[0] == 1
