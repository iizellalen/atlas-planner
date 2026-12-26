"""Weekly revision mode: each week revises for the next two IEs (exams after that week's Sunday)."""

from datetime import datetime, time, timedelta

from conftest import MON, at, cfg, local, win
from sqlalchemy import select

from planner import settings
from planner.engine.scheduler_greedy import schedule
from planner.engine.types import WorkItem
from planner.models import Exam, Task, Topic
from planner.services import demo, planning
from planner.timeutil import local_date, local_dt, week_start

NOW = local_dt(datetime(2026, 11, 28).date(), time(15, 0))  # Saturday
NEXT = week_start(local(NOW).date()) + timedelta(days=7)  # Mon 30 Nov
SAT, SUN = NEXT + timedelta(days=5), NEXT + timedelta(days=6)


def _exam(session, subject, day, hhmm="10:15"):
    e = Exam(title=f"IE {subject}", subject=subject, date=local_dt(day, time.fromisoformat(hhmm)), status="confirmed")
    session.add(e)
    session.flush()
    return e


def _weekly(session, ws=NEXT):
    return {(t.exam_id, t.source_ref.split(":", 3)[3]): t for t in session.scalars(
        select(Task).where(Task.source_ref.like(f"weekly:%:{ws.isoformat()}:%"), Task.status == "open"))}


# ------------------------------------------------------------------ which IEs
def test_monday_exam_of_next_week_is_ie_1_and_far_exams_are_skipped(session):
    meca = _exam(session, "Mécanique", NEXT + timedelta(days=7))  # Mon 7 Dec, morning
    phys = _exam(session, "Physique", NEXT + timedelta(days=14))
    _exam(session, "SHS", NEXT + timedelta(days=60))  # too far
    _exam(session, "Maths", NEXT + timedelta(days=3))  # inside the week itself: not this week's target
    assert [e.id for e in planning.weekly_ies(session, NEXT)] == [meca.id, phys.id]
    # the week after: Physique is #1, SHS still too far
    assert [e.id for e in planning.weekly_ies(session, NEXT + timedelta(days=7))] == [phys.id]


def test_sync_creates_weekday_and_weekend_pieces(session):
    meca = _exam(session, "Mécanique", NEXT + timedelta(days=7))
    phys = _exam(session, "Physique", NEXT + timedelta(days=14))
    session.add(Topic(exam_id=meca.id, name="Cinématique", status="kept", confidence=2, rated=True))
    session.add(Topic(exam_id=meca.id, name="Statique", status="kept", confidence=4, rated=True))
    session.flush()
    session.expire_all()
    planning.sync_all(session, NEXT, NOW)
    tasks = _weekly(session)
    assert tasks[(meca.id, "wd")].remaining_minutes == 180 and tasks[(phys.id, "wd")].remaining_minutes == 180
    for d in (SAT, SUN):
        a, b = tasks[(meca.id, f"we:{d.isoformat()}:a")], tasks[(meca.id, f"we:{d.isoformat()}:b")]
        assert a.remaining_minutes == 240 and local(a.exact_start).time() == time(10, 0)
        assert b.remaining_minutes == 120 and b.exact_start is None
    assert not any(e == phys.id and k.startswith("we:") for e, k in tasks)  # weekends are for IE #1 only
    assert tasks[(meca.id, "wd")].title == "Révision Mécanique — Cinématique, Statique"  # weakest topic first
    assert tasks[(phys.id, "wd")].title.endswith("general")
    # old-style revision is not created in weekly mode
    assert not list(session.scalars(select(Task).where(Task.source_ref.like("general:%"), Task.status == "open")))


def test_switching_to_spaced_drops_unplanned_weekly_tasks(session):
    _exam(session, "Mécanique", NEXT + timedelta(days=7))
    planning.sync_all(session, NEXT, NOW)
    assert _weekly(session)
    settings.set_(session, "revision_mode", "spaced")
    planning.sync_all(session, NEXT, NOW)
    assert not _weekly(session)
    assert list(session.scalars(select(Task).where(Task.source_ref.like("general:%"), Task.status == "open")))


# ------------------------------------------------------------------ the plan
def test_week_plan_weekdays_weekend_mornings_and_gym(session):
    demo.load_demo(session, now_dt=NOW)
    session.flush()
    meca = _exam(session, "Mécanique", NEXT + timedelta(days=7))
    res = planning.generate_proposal(session, NEXT, now_dt=NOW)
    blocks = planning.week_blocks(session, NEXT)
    mine = [b for b in blocks if b.task and b.task.exam_id == meca.id]
    weekday = [b for b in mine if b.task.source_ref.endswith(":wd")]
    assert sum(b.minutes for b in weekday) == 180
    assert all(local_date(b.start).weekday() < 5 and 60 <= b.minutes <= 240 for b in weekday)
    assert len({local_date(b.start) for b in weekday}) == len(weekday)  # one block per day
    for d in (SAT, SUN):
        first = [b for b in mine if b.task.source_ref.endswith(f"{d.isoformat()}:a")]
        assert len(first) == 1 and first[0].start == at(d, "10:00") and first[0].minutes == 240
        rest = [b for b in mine if b.task.source_ref.endswith(f"{d.isoformat()}:b")]
        assert all(local_date(b.start) == d and b.start >= at(d, "14:00") for b in rest)
        for g in (b for b in blocks if b.kind == "gym" and local_date(b.start) == d):
            assert g.end <= at(d, "10:00") or g.start >= at(d, "14:00")  # gym plans around the morning
    # the rest of Saturday's revision comes after the other tasks (by design). They fill the demo Saturday
    # (windows until 18:00), so what doesn't fit is said, never dropped silently…
    def rest_of_saturday():
        return sum(b.minutes for b in planning.week_blocks(session, NEXT)
                   if b.task and b.task.exam_id == meca.id and b.task.source_ref.endswith(f"{SAT.isoformat()}:b"))

    assert rest_of_saturday() >= 60 or any("Révision Mécanique" in w and "Sun 06/12" in w for w in res.warnings)
    # …and it is planned once those tasks are done
    others = {b.task_id for b in planning.week_blocks(session, NEXT)
              if local_date(b.start) == SAT and b.kind in ("project", "homework")}
    assert others
    for tid in others:
        session.get(Task, tid).status = "done"
    session.flush()
    planning.generate_proposal(session, NEXT, now_dt=NOW)
    assert rest_of_saturday() >= 60


def test_weekend_lunch_and_caps_defaults():
    lunch = [m for m in settings.DEFAULTS["meals"] if m["title"].startswith("Lunch")][0]
    assert (lunch["start"], lunch["end"]) == ("14:00", "15:30")
    caps = settings.DEFAULTS["daily_cap_min"]
    assert caps["3"] == 360 and caps["5"] == caps["6"] == 540
    assert sum(caps[str(d)] for d in range(5)) >= 14 * 60


# ------------------------------------------------------------------ engine rules
def test_energy_days_prefers_the_day_with_high_energy_time():
    tue, thu = MON + timedelta(days=1), MON + timedelta(days=3)
    windows = [win(tue, "19:30", "22:30"), win(thu, "17:00", "22:30", "high")]
    it = WorkItem(key="r", title="r", minutes=90, score=1.0, max_block=90, energy_days=True)
    res = schedule([it], windows, [], cfg())
    assert [local_date(b.start) for b in res.blocks] == [thu]


def test_rank_puts_revision_before_other_work_and_last_rank_after():
    windows = [win(MON, "19:30", "21:30")]  # room for one 90-min block + a bit
    other = WorkItem(key="o", title="o", minutes=90, score=9.0, max_block=90, min_chunk=90)
    rev = WorkItem(key="r", title="r", minutes=90, score=1.0, max_block=90, min_chunk=90, rank=2)
    res = schedule([other, rev], windows, [], cfg())
    assert [b.key for b in res.blocks] == ["r"]
    late = WorkItem(key="l", title="l", minutes=90, score=9.0, max_block=90, min_chunk=90, rank=9)
    res = schedule([late, other], windows, [], cfg())
    assert [b.key for b in res.blocks] == ["o"]


def test_old_sessions_with_only_proposals_are_dropped_but_approved_kept(session):
    from planner.models import Block

    e = _exam(session, "Mécanique", NEXT + timedelta(days=7))
    settings.set_(session, "revision_mode", "spaced")
    planning.sync_all(session, NEXT, NOW)
    old = list(session.scalars(select(Task).where(Task.source_ref.like(f"general:{e.id}:%"), Task.status == "open")))
    assert len(old) >= 2
    d = NEXT + timedelta(days=1)
    session.add(Block(task_id=old[0].id, start=at(d, "19:00"), end=at(d, "20:00"), state="proposed", kind="revision"))
    session.add(Block(task_id=old[1].id, start=at(d, "20:30"), end=at(d, "21:30"), state="approved", kind="revision"))
    session.flush()
    session.expire_all()
    settings.set_(session, "revision_mode", "weekly")
    planning.sync_all(session, NEXT, NOW)
    session.flush()
    session.expire_all()
    assert session.get(Task, old[0].id).status == "dropped" and not session.get(Task, old[0].id).blocks
    assert session.get(Task, old[1].id).status == "open"  # you approved it: kept


def test_ie_2_weekday_hours_are_placed_before_ie_1(session):
    meca = _exam(session, "Mécanique", NEXT + timedelta(days=7))
    phys = _exam(session, "Physique", NEXT + timedelta(days=14))
    planning.sync_all(session, NEXT, NOW)
    tasks = _weekly(session)
    r1 = planning.task_item(tasks[(meca.id, "wd")], session, 180, NOW).rank
    r2 = planning.task_item(tasks[(phys.id, "wd")], session, 180, NOW).rank
    assert r2 < r1 < planning.task_item(Task(title="x", category="other", est_minutes=30, remaining_minutes=30, base_priority=3, carry_count=0),
                                        session, 30, NOW).rank
