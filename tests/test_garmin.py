"""Addendum 3 B2: Garmin dashboard, read-only. A small garmin.db-shaped database built in the test."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import timedelta

import pytest
from sqlalchemy import select

from planner import settings
from planner.jobs import messages
from planner.models import Block, SecretaryAction, Task
from planner.services import coding, desk, garmin
from planner.timeutil import now, to_local, today, week_start

T = today()


def _rows(hrv_today=50.0, sleep="GOOD", base_days=28):
    """Baseline: HRV 55/65 (mean 60, sd 5.1), resting HR 48/52 (mean 50, sd 2.0)."""
    rows = [{"date": (T - timedelta(days=i)).isoformat(), "hrv_last_night_ms": 55.0 if i % 2 else 65.0,
             "resting_hr": 48.0 if i % 2 else 52.0, "sleep_score": 80.0, "sleep_quality": "GOOD",
             "body_battery_latest": 70.0} for i in range(1, base_days + 1)]
    return rows + [{"date": T.isoformat(), "hrv_last_night_ms": hrv_today, "resting_hr": 50.0, "sleep_score": 74.0,
                    "sleep_quality": sleep, "body_battery_latest": 62.0}]


# ---------------------------------------------------------------- the rule (Garmin's, minus load)
def test_readiness_follows_garmins_documented_rule():
    r = garmin.readiness(_rows(50.0), T)  # HRV z = -1.96 -> red
    assert r["verdict"] == "red" and r["line"].startswith("HRV: 50 ms vs your 28-d 60 ± 5 (z -2.0)")
    assert garmin.readiness(_rows(57.0), T)["verdict"] == "green"  # z -0.59
    assert garmin.readiness(_rows(56.0), T)["verdict"] == "amber"  # z -0.79, one amber
    assert garmin.readiness(_rows(56.0, "FAIR"), T)["verdict"] == "red"  # two ambers
    assert garmin.readiness(_rows(56.0), T, amber=1.0)["verdict"] == "green"  # your threshold
    few = garmin.readiness(_rows(50.0, "", base_days=10), T)  # < 14 baseline days, no sleep rating
    assert few["verdict"] == "unknown"
    assert [f["name"] for f in few["factors"]] == ["HRV", "Resting HR", "Sleep"]  # no load factor


# ---------------------------------------------------------------- reading garmin.db
def _db(path, rows, acts):
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE daily_wellness (date TEXT PRIMARY KEY, resting_hr REAL, sleep_score REAL, sleep_quality TEXT,
                                     hrv_last_night_ms REAL, hrv_status TEXT, body_battery_latest REAL);
        CREATE TABLE activities (activity_id INTEGER PRIMARY KEY, start_time TEXT NOT NULL, sport TEXT NOT NULL,
                                 title TEXT, duration_s REAL, source TEXT NOT NULL DEFAULT 'api');""")
    con.executemany("INSERT INTO daily_wellness (date, resting_hr, sleep_score, sleep_quality, hrv_last_night_ms, "
                    "body_battery_latest) VALUES (:date, :resting_hr, :sleep_score, :sleep_quality, :hrv_last_night_ms, "
                    ":body_battery_latest)", rows)
    con.executemany("INSERT INTO activities (start_time, sport, title, duration_s) VALUES (?, ?, ?, ?)", acts)
    con.commit()
    con.close()
    return path


def _local(dt):
    return to_local(dt).strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture()
def gdb(tmp_path, monkeypatch):
    gym_at = now() - timedelta(hours=3)
    p = _db(tmp_path / "garmin.db", _rows(50.0),
            [(_local(gym_at - timedelta(minutes=10)), "strength_training", "Push", 3600),
             (_local(now() - timedelta(days=1)), "running", "Footing", 1800),
             (_local(now() - timedelta(days=1)), "meditation", "Calm", 600)])
    monkeypatch.setenv("GARMIN_DB_PATH", str(p))
    return p, gym_at


def test_sync_brief_and_lighter_day(gdb, session):
    p, _ = gdb
    before = hashlib.sha256(p.read_bytes()).hexdigest()
    assert "readiness red" in garmin.sync(session)
    assert hashlib.sha256(p.read_bytes()).hexdigest() == before  # never written to
    line = garmin.brief_line(session)
    assert "sleep 74 (Good)" in line and "body battery 62" in line and "load not counted" in line and "8501" in line
    [r] = desk.needs_me(session, now())["readiness"]
    assert "Lighter day?" in r and "provisional" in r
    assert any("🔋" in x and "/overwhelmed" in x for x in messages.morning_content(session, now()))
    settings.set_(session, "readiness_lighter_at", "never")
    assert desk.needs_me(session, now())["readiness"] == []
    assert garmin.brief_line(session)  # the brief line stays


def test_bad_file_is_red_on_the_desk_and_keeps_the_last_snapshot(gdb, session, tmp_path, monkeypatch):
    garmin.sync(session)
    monkeypatch.setenv("GARMIN_DB_PATH", str(tmp_path / "gone.db"))
    assert "❌" in garmin.sync(session)
    assert ("Garmin", False, "file not found") in desk.sources(session)
    assert garmin.brief_line(session)  # last good data still used
    broken = tmp_path / "broken.db"
    sqlite3.connect(broken).execute("CREATE TABLE activities (x TEXT)").connection.close()  # schema changed
    monkeypatch.setenv("GARMIN_DB_PATH", str(broken))
    assert "❌" in garmin.sync(session)


def test_a_garmin_workout_proposes_gym_done(gdb, session):
    _, gym_at = gdb
    garmin.sync(session)
    t = Task(title="Gym", category="gym", source="gym")
    session.add(t)
    session.flush()
    session.add(Block(task_id=t.id, start=gym_at, end=gym_at + timedelta(minutes=90), state="approved", kind="gym",
                      title="Gym"))
    session.flush()
    out = coding.detect_done(session, now(), commits=None, subs=None, workouts=None)
    a = session.scalars(select(SecretaryAction).where(SecretaryAction.kind == "mark_done")).one()
    assert a.status == "proposed" and "Garmin workout" in a.title and out


def test_week_gym_counts_strength_vs_target(gdb, session):
    _, gym_at = gdb
    garmin.sync(session)
    g = garmin.week_gym(session, week_start(to_local(gym_at - timedelta(minutes=10)).date()))
    assert g["target"] == 3 and g["strength"] == 1 and g["other"] <= 1  # the meditation is never a workout
    assert garmin.week_gym(session, week_start(T) - timedelta(days=28)) == {"strength": 0, "other": 0, "target": 3}
