"""Phase 5: CP-SAT scheduler (never worse than greedy, soft preferences, fallback),
learned energy windows, Hevy "gym done" and Anki review tasks (fake APIs). No internet."""

from __future__ import annotations

from datetime import date, time, timedelta

import pytest
from sqlalchemy import select

from planner import config, settings
from planner.engine import scheduler_cpsat
from planner.engine.extras import learned_level
from planner.engine.scheduler_cpsat import check, schedule_cpsat
from planner.engine.scheduler_greedy import schedule
from planner.engine.types import WorkItem
from planner.models import Block, EnergyWindow, SecretaryAction, Task
from planner.services import catalog, coding, demo, energy, planning
from planner.timeutil import local_dt, to_local, week_start

from conftest import MON, busy, cfg, win

pytestmark = pytest.mark.skipif(not scheduler_cpsat.available(), reason="OR-Tools not installed")
NOW = local_dt(date(2026, 11, 28), time(15, 0))
DAYS = [MON + timedelta(days=i) for i in range(5)]


@pytest.fixture()
def s(session):
    catalog.ensure_defaults(session)
    session.flush()
    return session


# ---------------------------------------------------------------- CP-SAT (pure)
def test_cpsat_never_worse_than_greedy_and_valid():
    windows = [win(d, "18:00", "23:00") for d in DAYS]
    fixed = [busy(d, "19:00", "19:30", "routine", "Dinner") for d in DAYS]
    items = [WorkItem(f"t{i}", f"Task {i}", 120, 10 - i, task_id=i, kind="homework" if i % 2 else "course") for i in range(8)]
    c = cfg()
    g = schedule(items, windows, fixed, c, days=DAYS)
    r = schedule_cpsat(items, windows, fixed, c, days=DAYS)
    assert sum(b.minutes for b in r.blocks) >= sum(b.minutes for b in g.blocks)
    assert check(r, fixed, c) == []


def test_cpsat_avoids_late_starts():
    windows = [win(MON, "22:00", "23:30"), win(DAYS[1], "18:00", "20:00")]
    items = [WorkItem("a", "DM", 60, 5, task_id=1, kind="homework")]
    g = schedule(items, windows, [], cfg(), days=DAYS[:2])
    r = schedule_cpsat(items, windows, [], cfg(), days=DAYS[:2])
    assert to_local(g.blocks[0].start).hour == 22  # greedy: earliest day, even if late
    assert to_local(r.blocks[0].start).date() == DAYS[1]


def test_cpsat_splits_heavy_blocks_over_free_stretches():
    windows = [win(MON, "18:00", "20:30"), win(DAYS[1], "18:00", "20:30")]
    items = [WorkItem("a", "Maths DM", 60, 5, task_id=1, kind="homework"),
             WorkItem("b", "Physique DM", 60, 4, task_id=2, kind="homework")]
    g = schedule(items, windows, [], cfg(), days=DAYS[:2])
    r = schedule_cpsat(items, windows, [], cfg(), days=DAYS[:2])
    assert len({to_local(b.start).date() for b in g.blocks}) == 1  # greedy: back to back on Monday
    assert len({to_local(b.start).date() for b in r.blocks}) == 2


def test_cpsat_falls_back_to_greedy(monkeypatch):
    windows = [win(MON, "18:00", "20:00")]
    items = [WorkItem("a", "DM", 60, 5, task_id=1)]
    monkeypatch.setattr(scheduler_cpsat, "available", lambda: False)
    g = schedule(items, windows, [], cfg(), days=[MON])
    r = schedule_cpsat(items, windows, [], cfg(), days=[MON])
    assert [(b.start, b.end) for b in r.blocks] == [(b.start, b.end) for b in g.blocks]


def test_generate_proposal_with_cpsat(s):
    demo.load_demo(s, NOW)
    settings.set_(s, "solver", "cpsat")
    ws = week_start(NOW.date()) + timedelta(days=7)
    p = planning.generate_proposal(s, ws, NOW)
    assert p.created > 0
    blocks = sorted(planning.week_blocks(s, ws), key=lambda b: b.start)
    assert all(a.end <= z.start for a, z in zip(blocks, blocks[1:]))


# ---------------------------------------------------------------- learned energy windows
def test_learned_level_rule():
    assert learned_level(3, 3) is None  # not enough data
    assert learned_level(4, 5) == "high" and learned_level(3, 5) == "medium" and learned_level(1, 5) == "low"


def test_energy_suggestion_and_apply(s):
    w = s.scalars(select(EnergyWindow).where(EnergyWindow.weekday == 0, EnergyWindow.level == "medium")).first()
    hh, mm = map(int, w.start_time.split(":"))
    for i in range(5):  # five Mondays, all skipped
        d = MON - timedelta(days=7 * i)
        t = Task(title="DM", category="homework")
        s.add(t)
        s.flush()
        start = local_dt(d, time(hh, mm))
        s.add(Block(task_id=t.id, start=start, end=start + timedelta(minutes=45), state="approved", result="missed"))
    s.flush()
    sug = [x for x in energy.suggestions(s, local_dt(MON + timedelta(days=1), time(12, 0))) if x.window.id == w.id]
    assert sug and sug[0].level == "low" and sug[0].total == 5
    energy.apply(s, w.id, "low")
    assert w.level == "low"


# ---------------------------------------------------------------- Hevy + Anki
def test_hevy_workout_proposes_gym_done(s, monkeypatch):
    monkeypatch.setenv("HEVY_API_KEY", "k")
    settings.set_(s, "hevy_enabled", True)
    t = Task(title="Gym", category="gym", est_minutes=90, remaining_minutes=90, week_start=week_start(NOW.date()))
    s.add(t)
    s.flush()
    start = NOW - timedelta(hours=4)
    b = Block(task_id=t.id, start=start, end=start + timedelta(minutes=90), state="approved", kind="gym", title="Gym")
    s.add(b)
    s.flush()
    coding.detect_done(s, NOW, workouts=lambda since: [start + timedelta(minutes=5)])
    a = s.scalars(select(SecretaryAction).where(SecretaryAction.dedupe_key == f"mark_done:{b.id}")).one()
    assert a.status == "proposed" and "Hevy" in a.title
    assert config.env("HEVY_API_KEY") == "k"


def test_anki_review_task_once_a_day(s):
    assert coding.anki_review(s, NOW, count=lambda: 10) == []  # under the threshold
    out = coding.anki_review(s, NOW, count=lambda: 120)
    assert out == ["anki: done"]  # level 1: added automatically, undoable
    t = s.scalars(select(Task).where(Task.source == "anki")).one()
    assert t.title == "Anki reviews (120 due)" and t.est_minutes == 20
    assert coding.anki_review(s, NOW, count=lambda: 150) == []  # same day: not twice

    def closed():
        raise ConnectionError

    assert coding.anki_review(s, NOW + timedelta(days=1), count=closed)[0].startswith("anki unreachable")
