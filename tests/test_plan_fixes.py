"""Phase 1 fixes: wrong plans.

Fix 1: a block that finishes the task closes it; later blocks of that task are ignored.
Fix 2: tasks with the least slack before their deadline are placed first (deterministic).
Fix 3: re-plans don't shuffle approved blocks for a tiny gain.
"""

from datetime import timedelta


from conftest import MON, at, cfg, win

from planner.engine.replan import BlockOutcome, TaskState, apply_checkin
from planner.models import Block, Task
from planner.services import checkin, planning

DAYS = [MON + timedelta(days=i) for i in range(7)]


# --------------------------------------------------------------------------- Fix 1
def test_finished_then_missed_keeps_the_task_closed():
    after = apply_checkin(
        TaskState(120, carry_count=1),
        [BlockOutcome(60, "done", finished_task=True), BlockOutcome(60, "missed")],
    )
    assert after.status == "done"
    assert after.remaining_minutes == 0
    assert after.carry_count == 1  # unchanged


def test_done_to_zero_then_missed_closes_the_task():
    """No Half anywhere: work reached 0 minutes left, a later missed block doesn't reopen it."""
    after = apply_checkin(TaskState(60), [BlockOutcome(60, "done"), BlockOutcome(60, "missed")])
    assert after.status == "done" and after.carry_count == 0


def test_half_still_never_closes_a_task():
    after = apply_checkin(TaskState(30), [BlockOutcome(30, "done"), BlockOutcome(30, "half", fraction_left=0.0)])
    assert after.status == "open" and after.remaining_minutes > 0
    after = apply_checkin(TaskState(60), [BlockOutcome(60, "half", fraction_left=0.0), BlockOutcome(60, "done")])
    assert after.status == "open" and after.remaining_minutes > 0


def test_finished_block_ignores_a_later_half():
    after = apply_checkin(TaskState(90), [BlockOutcome(45, "done", finished_task=True), BlockOutcome(45, "half")])
    assert after.status == "done" and after.carry_count == 0


def test_checkin_two_blocks_same_day_finished_then_missed(session):
    """DB level: the task stays closed and is not in next week's plan."""
    d = MON
    t = Task(title="DM physique", category="homework", base_priority=3, est_minutes=120, remaining_minutes=120,
             carry_count=1)
    session.add(t)
    session.flush()
    # entered in reverse order on purpose: the check-in must use block time order
    b2 = Block(task_id=t.id, start=at(d, "21:00"), end=at(d, "22:00"), state="approved", kind="homework", title=t.title)
    b1 = Block(task_id=t.id, start=at(d, "19:45"), end=at(d, "20:45"), state="approved", kind="homework", title=t.title)
    session.add_all([b2, b1])
    session.flush()
    later = at(d, "22:30")
    checkin.submit_checkin(session, [checkin.CheckinEntry(b2.id, "missed"),
                                     checkin.CheckinEntry(b1.id, "done", finished_task=True)], now_dt=later)
    session.flush()
    session.refresh(t)
    assert t.status == "done" and t.carry_count == 1 and t.remaining_minutes == 0

    nxt = MON + timedelta(days=7)
    planning.generate_proposal(session, nxt, now_dt=later)
    titles = [b.title for b in planning.week_blocks(session, nxt)]
    assert "DM physique" not in titles


# --------------------------------------------------------------------------- Fix 2
from planner.engine.scheduler_greedy import schedule  # noqa: E402
from planner.engine.types import WorkItem  # noqa: E402


def _fix2_inputs():
    # Only Monday and Tuesday evenings have room (2 h each).
    windows = [win(MON, "19:30", "21:30"), win(MON + timedelta(days=1), "19:30", "21:30")]
    project = WorkItem("task:1", "Big project", 240, score=10.0, task_id=1, max_block=120)  # important, no deadline
    homework = WorkItem("task:2", "DM due Tuesday", 60, score=3.0, task_id=2, kind="homework",
                        deadline=at(MON + timedelta(days=1), "23:59"))
    return [project, homework], windows


def test_deadline_task_fits_before_a_more_important_task_without_deadline():
    items, windows = _fix2_inputs()
    res = schedule(items, windows, [], cfg(), days=DAYS[:3])
    assert not [u for u in res.unplaced if u.reason == "deadline"], res.warnings
    assert not any("Overload" in w for w in res.warnings)
    hw = [b for b in res.blocks if b.task_id == 2]
    assert sum(b.minutes for b in hw) == 60
    assert sum(b.minutes for b in res.blocks if b.task_id == 1) > 0  # the project still gets the rest


def test_least_slack_first_then_score_then_id():
    """Two deadline tasks: the one with less room before its deadline goes first even with a lower score."""
    windows = [win(d, "19:30", "20:30") for d in DAYS[:3]]  # 1 h per day, Mon–Wed
    tight = WorkItem("task:5", "Due Monday", 60, score=1.0, task_id=5, deadline=at(MON, "23:59"))
    loose = WorkItem("task:4", "Due Wednesday", 120, score=9.0, task_id=4, deadline=at(DAYS[2], "23:59"))
    res = schedule([loose, tight], windows, [], cfg(), days=DAYS[:3])
    assert not res.unplaced
    mon = [b for b in res.blocks if b.start < at(MON, "23:59")]
    assert [b.task_id for b in mon] == [5]


def test_schedule_is_deterministic():
    import random

    windows = [win(d, "19:30", "22:30") for d in DAYS] + [win(DAYS[5], "09:30", "12:30", "high")]
    items = [
        WorkItem(f"task:{i}", f"T{i}", 30 + 15 * (i % 5), score=float(i % 3), task_id=i,
                 deadline=at(DAYS[i % 7], "23:00") if i % 2 else None)
        for i in range(1, 16)
    ]

    def run(order):
        r = schedule(order, windows, [], cfg(), days=DAYS)
        return [(b.key, b.start, b.end) for b in r.blocks], [(u.key, u.minutes) for u in r.unplaced]

    first = run(items)
    rng = random.Random(7)
    for _ in range(20):
        shuffled = list(items)
        rng.shuffle(shuffled)
        assert run(shuffled) == first


# --------------------------------------------------------------------------- Fix 3
from planner.engine.replan import replan  # noqa: E402
from planner.engine.types import PlacedBlock  # noqa: E402

H0, H1 = at(MON, "08:00"), at(DAYS[6], "23:59")


def test_approved_block_stays_put_when_the_gain_is_small():
    windows = [win(DAYS[1], "19:30", "20:30")]
    approved = PlacedBlock("task:2", "C++", at(DAYS[1], "19:30"), at(DAYS[1], "20:30"), task_id=2, score=1.0,
                           block_id=20)
    carried = [WorkItem("task:1", "Flashcards", 20, 9.0, task_id=1)]  # higher score, only 20 min to gain
    res = replan(carried, [approved], windows, [], cfg(), DAYS, H0, H1, min_gain_min=30)
    assert not res.removed_block_ids and not res.moved and not res.new_blocks
    assert [q.title for q in res.queued] == ["Flashcards"]


def test_gain_at_threshold_may_displace():
    windows = [win(DAYS[1], "19:30", "20:30")]
    approved = PlacedBlock("task:2", "C++", at(DAYS[1], "19:30"), at(DAYS[1], "20:30"), task_id=2, score=1.0,
                           block_id=20)
    carried = [WorkItem("task:1", "DM", 30, 9.0, task_id=1)]
    res = replan(carried, [approved], windows, [], cfg(), DAYS, H0, H1, min_gain_min=30)
    assert 20 in res.removed_block_ids or res.moved


def test_a_missed_deadline_may_displace_even_for_a_small_gain():
    windows = [win(DAYS[1], "19:30", "20:30")]
    approved = PlacedBlock("task:2", "C++", at(DAYS[1], "19:30"), at(DAYS[1], "20:30"), task_id=2, score=1.0,
                           block_id=20)
    carried = [WorkItem("task:1", "Quiz prep", 20, 9.0, task_id=1, deadline=at(DAYS[2], "00:00"))]
    res = replan(carried, [approved], windows, [], cfg(), DAYS, H0, H1, min_gain_min=30)
    assert [b.title for b in res.new_blocks] == ["Quiz prep"]


def test_displaced_block_tries_its_own_day_first():
    # Free evenings Mon + Tue; Wednesday has room after the approved block.
    windows = [win(MON, "19:30", "22:30"), win(DAYS[1], "19:30", "22:30"), win(DAYS[2], "19:30", "22:30")]
    approved = PlacedBlock("task:2", "C++", at(DAYS[2], "19:30"), at(DAYS[2], "20:30"), task_id=2, score=1.0,
                           block_id=20)
    # The carried task can only use Wednesday 19:30–20:30 (earliest + deadline), i.e. exactly the approved slot.
    carried = [WorkItem("task:1", "TP report", 60, 9.0, task_id=1, earliest=at(DAYS[2], "19:00"),
                        deadline=at(DAYS[2], "20:30"))]
    res = replan(carried, [approved], windows, [], cfg(), DAYS, H0, H1, min_gain_min=30)
    assert res.moved and res.moved[0][0] == 20
    assert res.moved[0][1].start.date() == at(DAYS[2], "21:00").date()
    assert res.moved[0][1].start >= at(DAYS[2], "20:40")  # after the new block + 10-min buffer


def test_extras_that_dont_fit_are_reported():
    windows = [win(DAYS[1], "19:30", "20:30")]
    res = replan([], [], windows, [], cfg(), DAYS, H0, H1,
                 extras=[WorkItem("task:5", "Big new task", 300, 2.0, task_id=5)])
    assert any("Big new task" in w and "don't fit" in w for w in res.warnings)


# --------------------------------------------------------------------------- constants -> settings
def test_planning_constants_live_in_settings(session):
    from planner import settings

    for key, value in [("lead_min", 15), ("goal_behind_boost", 1.2), ("weak_topic_gap_factor", 0.7),
                       ("auto_task_priority", 3), ("general_revision_sessions", {"coef_2_plus": 4, "other": 3}),
                       ("long_tp_min", 150), ("replan_min_gain_min", 30)]:
        assert settings.get(session, key) == value
    now_dt = at(MON, "10:00")
    assert planning.build_context(session, MON, now_dt).horizon_start == at(MON, "10:15")
    settings.set_(session, "lead_min", 60)
    assert planning.build_context(session, MON, now_dt).horizon_start == at(MON, "11:00")


# --------------------------------------------------------------------------- shared placement validator
def _class_and_block(session):
    from planner.models import Event

    session.add(Event(source="ade", uid="c1", title="Maths", kind="CM", start=at(MON, "14:00"), end=at(MON, "16:00"),
                      is_fixed=True))
    t = Task(title="DM", category="homework", est_minutes=60, remaining_minutes=60)
    session.add(t)
    session.flush()
    other = Block(task_id=t.id, start=at(MON, "18:00"), end=at(MON, "19:00"), state="approved", kind="homework", title="DM a")
    b = Block(task_id=t.id, start=at(MON, "20:00"), end=at(MON, "21:00"), state="approved", kind="homework", title="DM b")
    session.add_all([other, b])
    session.flush()
    return b


def test_manual_move_needs_no_buffer_but_never_overlaps(session):
    b = _class_and_block(session)
    errs = planning.move_block(session, b.id, at(MON, "17:30"), 60)  # 17:30–18:30 overlaps "DM a" (18:00)
    assert errs and "Overlaps" in errs[0]
    assert planning.move_block(session, b.id, at(MON, "16:55"), 60) == []  # ends 17:55, 5 min before "DM a": fine
    assert planning.move_block(session, b.id, at(MON, "16:05"), 60) == []  # 5 min after the class: fine


def test_placement_validator_grid_and_allowed_hours(session):
    b = _class_and_block(session)
    assert any("5-minute" in e for e in planning.check_placement(session, at(MON, "16:12"), 60, b.id))
    assert any("5-minute" in e for e in planning.check_placement(session, at(MON, "16:10"), 42, b.id))
    assert any("hours" in e for e in planning.check_placement(session, at(MON, "06:00"), 30, b.id))  # before wake-up
    assert any("hours" in e for e in planning.check_placement(session, at(MON, "22:45"), 30, b.id))  # past bedtime 23:00
    assert any("fixed event" in e for e in planning.check_placement(session, at(MON, "15:00"), 30, b.id))
    assert planning.check_placement(session, at(MON, "21:30"), 60, b.id) == []
