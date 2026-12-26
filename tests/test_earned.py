"""A plan that earns its size: the allowance, the week planned under it, the page, the card and the CLI."""

from __future__ import annotations

from datetime import datetime, time, timedelta

import pytest
from conftest import at
from sqlalchemy import select

from planner import settings
from planner.db import session_scope
from planner.engine import earned as engine
from planner.engine.earned import WEEK, Evidence, block_evidence
from planner.models import Block, Exam, Task
from planner.services import catalog, checkin, earned, planning, weekplan
from planner.timeutil import local_date, local_dt, now, today, week_start

from tests.test_web import client, demo_db  # noqa: F401  (fixtures)

WS = datetime(2026, 11, 30).date()  # the week being planned (Monday)
NOW = at(WS - timedelta(days=1), "18:30")  # Sunday evening before


def ev(done: int, total: int, minutes: int = 60, day=WS) -> Evidence:
    out = Evidence()
    for i in range(total):
        out += block_evidence(day + timedelta(days=i % 7), minutes, "done" if i < done else "missed", minutes if i < done else 0)
    return out


def level(weeks: list[Evidence | None], in_progress: Evidence | None = None):
    """The allowance of the week after `weeks`."""
    hist = {WS - (len(weeks) - i) * WEEK: e for i, e in enumerate(weeks) if e}
    if in_progress:
        hist[WS] = in_progress
    return engine.allowance(hist, WS, WS, 60, 0.7, 540).level


# ------------------------------------------------------------------ the rule
def test_allowance_starts_small_grows_holds_and_shrinks():
    assert level([]) is None and level([ev(0, 4)]) is None  # not enough check-ins: normal caps
    assert level([ev(8, 10)]) is None  # the user finishes the user's plan: nothing to cut
    bad, good, mid = ev(1, 16), ev(5, 6), ev(3, 6)
    assert level([bad]) == 60
    assert level([bad, good]) == 80 and level([bad, good, good]) == 105
    assert level([bad, good, mid]) == 80
    assert level([bad, good, good, bad]) == 90
    assert level([bad, bad, bad]) == 60  # never under the start
    assert level([bad] + [good] * 20) == 540  # never above the user's own caps


def test_starts_at_what_he_really_did_when_that_is_more():
    assert level([ev(7, 21, 120)]) == 120


def test_quiet_weeks_and_pooling():
    bad, good = ev(1, 16), ev(5, 6)
    assert level([bad, None]) == 60  # one quiet week changes nothing
    assert level([bad, None, None]) is None  # two: no evidence
    assert level([bad, ev(3, 3), ev(3, 3)]) == 80  # small weeks count together
    assert level([bad, good, None, None, bad]) == 60


def test_week_in_progress_only_makes_it_lighter():
    assert level([], ev(0, 9)) == 60
    assert level([ev(1, 16), ev(5, 6)], ev(0, 9)) == 70
    assert level([ev(1, 16)], ev(9, 9)) == 60  # growth waits for next week
    # planning two weeks ahead: empty future weeks are not "quiet" weeks
    assert engine.allowance({WS - WEEK: ev(1, 16)}, WS + 2 * WEEK, WS, 60, 0.7, 540).level == 60


def test_half_and_early_finish():
    assert block_evidence(WS, 60, "done", 20).rate == 1.0
    assert block_evidence(WS, 60, "half", 30).rate == 0.5 and block_evidence(WS, 60, "half", 30).finished == 0


def test_share_and_room():
    assert engine.share_blocks(5, 3, 3) == (3, 2) and engine.share_blocks(10, 2, 2) == (2, 2)
    assert engine.share_blocks(4, 3, 0) == (3, 0) and engine.share_blocks(0, 2, 2) == (0, 0)
    days = {WS + timedelta(days=i): 60 for i in range(3)}
    assert list(engine.room_after(days, [(90, at(WS + timedelta(days=2), "00:00"))]).values()) == [0, 30, 60]
    assert list(engine.room_after(days, [(300, at(WS + timedelta(days=1), "00:00"))]).values()) == [0, 60, 60]


# ------------------------------------------------------------------ planning
@pytest.fixture()
def s(session):
    catalog.ensure_defaults(session)
    return session


def history(s, done: int, total: int, ws=WS - WEEK, kind="homework"):
    t = Task(title="Old work", category=kind, est_minutes=60, remaining_minutes=0, status="done")
    s.add(t)
    s.flush()
    for i in range(total):
        st = at(ws + timedelta(days=i % 7), f"{8 + i // 7 * 2:02d}:00")
        ok = i < done
        s.add(Block(task_id=t.id, start=st, end=st + timedelta(hours=1), state="approved", kind=kind, title=t.title,
                    result="done" if ok else "missed", actual_minutes=60 if ok else 0))
    s.flush()
    s.expire_all()


def exams(s):
    for subject, days in (("Mécanique", 7), ("Physique", 14)):
        s.add(Exam(title=f"IE {subject}", subject=subject, date=local_dt(WS + timedelta(days=days), time(10, 15)),
                   status="confirmed"))
    s.flush()


def task(s, title, minutes, due=None, category="homework"):
    t = Task(title=title, category=category, est_minutes=minutes, remaining_minutes=minutes, deadline=due, base_priority=2)
    s.add(t)
    s.flush()
    return t


def loads(s, ws=WS):
    out: dict = {}
    for b in planning.week_blocks(s, ws):
        if b.kind != "gym":
            out[local_date(b.start)] = out.get(local_date(b.start), 0) + b.minutes
    return out


def test_caps_follow_history_and_travel_days(s):
    history(s, 1, 16)
    trip = WS + timedelta(days=2)
    settings.set_(s, "travel_days", [trip.isoformat()])
    settings.set_(s, "travel_cap_min", 90)
    settings.set_(s, "daily_cap_min", {**settings.DEFAULTS["daily_cap_min"], "4": 45})
    cfg = planning.scheduler_config(s, WS, NOW)
    assert cfg.earned_min == 60 and cfg.cap_for(WS) == 60 and cfg.cap_for(trip) == 60
    assert cfg.cap_for(WS + timedelta(days=4)) == 45  # the user's own cap is lower
    # twice = the same; bad blocks of a travel day and gym don't count
    assert planning.scheduler_config(s, WS, NOW) == cfg
    settings.set_(s, "travel_days", [(WS - WEEK + timedelta(days=i)).isoformat() for i in range(7)])
    assert planning.scheduler_config(s, WS, NOW).earned_min is None


def test_gym_does_not_count(s):
    history(s, 0, 7, kind="gym")
    assert planning.scheduler_config(s, WS, NOW).earned_min is None


def test_switch_and_full_week(s):
    history(s, 1, 16)
    earned.set_full_week(s, WS, True)
    assert planning.scheduler_config(s, WS, NOW).cap_for(WS) == 150
    assert planning.scheduler_config(s, WS - WEEK, NOW).cap_for(WS) == 60  # only that week
    earned.set_full_week(s, WS, False)
    earned.set_enabled(s, False)
    assert planning.scheduler_config(s, WS, NOW).cap_for(WS) == 150


def test_minimum_per_day(s):
    history(s, 1, 16)
    earned.set_min(s, 120)
    cfg = planning.scheduler_config(s, WS, NOW)
    assert cfg.earned_min == 120 and cfg.cap_for(WS) == 120
    assert earned.status(s, NOW)["min"] == 120
    for bad in (0, 29, 601):
        with pytest.raises(ValueError):
            earned.set_min(s, bad)
    assert settings.get(s, "earned_start_min") == 120


def test_small_week_revision_first_and_calm_warnings(s):
    exams(s)
    task(s, "Side project", 600, category="project")
    task(s, "CS50", 300, category="course")
    history(s, 1, 16)
    p = planning.generate_proposal(s, WS, NOW)
    load = loads(s)
    assert load and max(load.values()) <= 60
    blocks = [b for b in planning.week_blocks(s, WS) if b.kind != "gym"]
    assert len(blocks) == 7 and {b.kind for b in blocks} == {"revision"}
    refs = [b.task.source_ref for b in blocks]
    assert sum("we:" in r for r in refs) == 2
    assert not any("Overload" in w or "over capacity" in w for w in p.warnings) and len(p.warnings) <= 3
    assert planning.capacity(s, WS).cap == 7 * 60
    before = [(b.task_id, b.start, b.end) for b in planning.week_blocks(s, WS)]
    planning.generate_proposal(s, WS, NOW)
    assert [(b.task_id, b.start, b.end) for b in planning.week_blocks(s, WS)] == before


def test_full_week_brings_the_whole_budget_back(s):
    exams(s)
    history(s, 1, 16)
    planning.generate_proposal(s, WS, NOW)

    def budget():
        return sum(t.remaining_minutes for t in s.scalars(
            select(Task).where(Task.source_ref.like(f"weekly:%:{WS}:%"), Task.status == "open")))

    assert budget() == 7 * 60
    earned.set_full_week(s, WS, True)
    planning.generate_proposal(s, WS, NOW)
    assert budget() == 180 * 2 + 360 * 2


def test_hard_deadline_goes_first_and_is_never_silent(s):
    exams(s)
    due = at(WS + timedelta(days=4), "18:00")  # planned to finish the day before
    dm = task(s, "DM Physique", 120, due)
    history(s, 1, 16)
    p = planning.generate_proposal(s, WS, NOW)
    assert sum(b.minutes for b in planning.week_blocks(s, WS) if b.task_id == dm.id) == 120
    assert sum(b.kind == "revision" for b in planning.week_blocks(s, WS)) == 5
    assert not any("Left out" in w for w in p.warnings)
    dm.remaining_minutes = dm.est_minutes = 600
    s.flush()
    p = planning.generate_proposal(s, WS, NOW)
    line = [w for w in p.warnings if w.startswith("Left out")]
    assert len(line) == 1 and "DM Physique" in line[0]
    # the weekend stays for the exam
    assert sum(b.kind == "revision" for b in planning.week_blocks(s, WS)) >= 2


def test_replan_is_calm_and_keeps_approved_blocks(s):
    exams(s)
    planning.generate_proposal(s, WS, NOW)
    planning.approve_week(s, WS)
    history(s, 1, 16)
    task(s, "DM Chimie", 240, at(WS + timedelta(days=4), "18:00"))
    kept = {b.id for b in planning.week_blocks(s, WS, ("approved",))}
    r = checkin.propose_replan(s, at(WS, "07:00")).result
    assert not r.removed_block_ids and {b.id for b in planning.week_blocks(s, WS, ("approved",))} == kept
    assert len(r.warnings) <= 2 and any("DM Chimie" in w for w in r.warnings)


def test_week_propose_uses_the_same_caps_and_names_what_is_left(s):
    history(s, 1, 16)
    dm = task(s, "DM Physique", 180, at(WS + timedelta(days=4), "18:00"))
    out = weekplan.propose(s, {"week": WS.isoformat(), "replace": True, "blocks": [
        {"task_id": dm.id, "start": f"{WS}T18:00", "end": f"{WS}T19:00"},
        {"task_id": dm.id, "start": f"{WS}T20:00", "end": f"{WS}T21:00"}]}, NOW)
    assert len(out["placed"]) == 1 and "daily cap" in out["rejected"][0]["reason"]
    assert "DM Physique” 2h" in out["left_out"][0]
    assert "Mon 60" in weekplan.planning_prompt(s, NOW)
    earned.set_enabled(s, False)
    assert weekplan.planning_prompt(s, NOW) == weekplan.PLANNING_PROMPT


def test_start_below_an_hour_still_places_revision(s):
    exams(s)
    settings.set_(s, "earned_start_min", 30)
    history(s, 0, 16)
    planning.generate_proposal(s, WS, NOW)
    load = loads(s)
    assert load and set(load.values()) == {30} and any(b.kind == "revision" for b in planning.week_blocks(s, WS))


def test_why(s):
    history(s, 1, 16)
    e = earned.status(s, at(WS, "09:00"))
    assert e["why"] == ("You finished 1 of 16 last week, so days are 1h. "
                        "Finish most of a week and the next one grows to 1h20.")
    assert e["today_min"] == e["next_level"] == 60 and e["weeks"][1]["ev"].checked == 16


# ------------------------------------------------------------------ page, card, CLI
def test_page_and_buttons(client, demo_db):  # noqa: F811
    assert "Earned plan" in client.get("/earned").text
    client.post("/earned/full-week", data={"on": "1", "week": "this"})
    with session_scope(demo_db) as s:
        assert earned.full_week(s, week_start(today()))
    assert "as you asked" in client.get("/earned").text
    page = client.post("/earned/min", data={"minutes": "120"}).text
    assert 'value="120"' in page and "Minimum per day: 2h" in page
    assert "30 to 600" in client.post("/earned/min", data={"minutes": "5"}).text
    client.post("/earned/toggle", data={"on": "0"})
    assert "Switched off" in client.get("/earned").text and client.get("/earned/card").text == ""


def test_card_one_block(client, demo_db, monkeypatch):  # noqa: F811
    from planner.web.routes import earned as route

    noon = at(WS, "12:00")
    monkeypatch.setattr(route, "now", lambda: noon)
    with session_scope(demo_db) as s:
        s.query(Block).delete()
        rows = [("Homework", "homework", "13:00"), ("Révision <b>", "revision", "15:00"), ("Early", "revision", "08:00")]
        for title, kind, h in rows:
            t = task(s, title, 60, category=kind)
            s.add(Block(task_id=t.id, start=at(WS, h), end=at(WS, h) + timedelta(hours=1), state="approved", kind=kind, title=title))
    html = client.get("/earned/card").text
    assert html.count("<form") == 1 and "Révision &lt;b&gt;" in html and "Early" not in html
    assert html.index("Révision") < html.index("Optional after that") < html.index("Homework")
    with session_scope(demo_db) as s:
        s.query(Block).delete()
    assert client.get("/earned/card").text == ""


def test_cli(db_path):
    from planner.cli import build_parser
    from planner.cli_ext import earned as ext

    with session_scope(db_path) as s:
        assert ext.run(s, build_parser().parse_args(["earned"]))["enabled"] is True
        ext.run(s, build_parser().parse_args(["earned", "full-week"]))
        assert earned.full_week(s, week_start(local_date(now())))
        ext.run(s, build_parser().parse_args(["earned", "full-week", "--off"]))
        assert ext.run(s, build_parser().parse_args(["earned", "set-min", "120"]))["minimum"] == 120
        with pytest.raises(ValueError):
            ext.run(s, build_parser().parse_args(["earned", "set-min"]))
        assert not earned.full_week(s, week_start(local_date(now())))
