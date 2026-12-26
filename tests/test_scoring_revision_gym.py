"""Scoring math, estimate correction, spaced revision and gym rules."""

from datetime import date, timedelta

import pytest
from conftest import MON, at, busy, cfg, local, win

from planner.engine.gym import plan_gym
from planner.engine.revision import revision_dates, session_plan, sessions_for_confidence
from planner.engine.scoring import compound, correction_ratio, needs_anti_snowball, score, urgency
from planner.engine.types import WorkItem
from planner.timeutil import add_minutes, local_date


# --- scoring -------------------------------------------------------------------
def test_compound_grows_then_caps_at_3():
    assert compound(0) == 1.0
    assert compound(1) == pytest.approx(1.3)
    assert compound(3) == pytest.approx(2.197)
    assert compound(5) == 3.0 and compound(10) == 3.0


def test_urgency_increases_as_deadline_gets_close():
    now = at(MON, "12:00")
    assert urgency(None, now) == 1.0
    vals = [urgency(now + timedelta(days=d), now) for d in (14, 7, 3, 1, 0)]
    assert vals == sorted(vals)
    assert vals[-1] == 4.0
    assert urgency(now - timedelta(days=2), now) == 4.0  # overdue = max


def test_score_formula():
    now = at(MON, "12:00")
    s = score(3, None, 2, now, coefficient=2.0)
    assert s == pytest.approx(3 * 1.0 * 1.69 * 1.5)
    assert score(3, None, 0, now, committed=True) == pytest.approx(4.5)


def test_anti_snowball_trigger_at_three():
    assert not needs_anti_snowball(2)
    assert needs_anti_snowball(3)
    assert not needs_anti_snowball(4, decided_at_carry=3)
    assert needs_anti_snowball(6, decided_at_carry=3)


def test_estimate_correction_needs_three_samples_and_is_clamped():
    assert correction_ratio([(60, 90), (60, 90)]) == 1.0
    assert correction_ratio([(60, 85), (45, 60), (60, 75)]) == pytest.approx(1.33)
    assert correction_ratio([(10, 100)] * 3) == 2.0


# --- revision ---------------------------------------------------------------------
def test_sessions_by_confidence():
    assert [sessions_for_confidence(c) for c in (1, 2, 3, 4, 5)] == [4, 4, 3, 2, 2]


def test_revision_spacing_last_session_day_before():
    today = date(2026, 12, 1)
    exam = today + timedelta(days=20)
    dates = revision_dates(today, exam, 3)
    assert dates[-1] == exam - timedelta(days=1)
    gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
    assert gaps == [3, 3]  # 15% of 20 days
    assert all(today <= d < exam for d in dates)


def test_revision_compresses_when_exam_is_close():
    today = date(2026, 12, 1)
    dates = revision_dates(today, today + timedelta(days=3), 4)
    assert dates == [today, today + timedelta(days=1), today + timedelta(days=2)]
    assert revision_dates(today, today, 3) == []
    assert revision_dates(today, today + timedelta(days=1), 3) == [today]


def test_revision_never_starts_beyond_horizon():
    today = date(2026, 12, 1)
    exam = today + timedelta(days=60)
    dates = revision_dates(today, exam, 4, horizon_days=21)
    assert min(dates) >= exam - timedelta(days=21)


def test_retrieval_first_templates():
    desc, tiny = session_plan("Intégrales", 1, 3)
    assert "Closed book" in desc and "Intégrales" in tiny
    assert "TD" in session_plan("X", 2, 3)[0]
    assert "Final check" in session_plan("X", 3, 3)[0]


# --- gym -----------------------------------------------------------------------------
def _gym_setup():
    days = [MON + timedelta(days=i) for i in range(7)]
    windows = [win(d, "12:00", "21:00", "gym") for d in days]
    bedtimes = {d: at(d, "23:00") for d in days}
    sessions = [WorkItem(f"gym{i}", f"Gym {i}", 90, 1.0, task_id=i) for i in range(3)]
    return days, windows, bedtimes, sessions


def test_gym_target_spacing_and_bedtime():
    days, windows, bedtimes, sessions = _gym_setup()
    blocks, unplaced = plan_gym(sessions, days, windows, [], [], cfg(), bedtimes, bedtime_gap_h=2)
    assert len(blocks) == 3 and not unplaced
    chosen = sorted(local_date(b.start) for b in blocks)
    assert all((b - a).days >= 2 for a, b in zip(chosen, chosen[1:]))  # a rest day in between
    for b in blocks:
        assert b.end <= add_minutes(bedtimes[local_date(b.start)], -120)
        assert not b.counts_toward_cap


def test_gym_prefers_light_days_and_avoids_eve_of_exam():
    days, windows, bedtimes, sessions = _gym_setup()
    class_minutes = {MON: 480, MON + timedelta(days=1): 420, MON + timedelta(days=2): 120,
                     MON + timedelta(days=3): 480, MON + timedelta(days=4): 360}
    exam_days = {MON + timedelta(days=6)}  # exam on Sunday -> Saturday penalised
    blocks, _ = plan_gym(sessions, days, windows, [], [], cfg(), bedtimes, 2, class_minutes, exam_days)
    chosen = {local_date(b.start) for b in blocks}
    assert MON + timedelta(days=2) in chosen  # Wednesday: light day
    assert MON + timedelta(days=6) not in chosen  # exam day


def test_gym_respects_busy_time():
    days, windows, bedtimes, sessions = _gym_setup()
    fixed = [busy(d, "08:00", "18:00") for d in days]  # classes all day, every day
    blocks, _ = plan_gym(sessions[:1], days, windows, fixed, [], cfg(), bedtimes, 2)
    # home buffer: 18:00 + 45 min, must end by 21:00 -> 18:45–20:15
    assert local(blocks[0].start).strftime("%H:%M") == "18:45"
