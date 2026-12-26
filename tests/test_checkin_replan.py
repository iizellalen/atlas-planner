"""Night check-in math (Half handling, carry-over, anti-snowball) and re-plan."""

from datetime import timedelta

from conftest import MON, at, busy, cfg, win

from planner.engine.replan import BlockOutcome, TaskState, apply_checkin, replan
from planner.engine.types import PlacedBlock, WorkItem

DAYS = [MON + timedelta(days=i) for i in range(7)]


# --- check-in ------------------------------------------------------------------------
def test_done_reduces_remaining_and_finishes_task():
    t = TaskState(remaining_minutes=120)
    after = apply_checkin(t, [BlockOutcome(60, "done")])
    assert after.remaining_minutes == 60 and after.status == "open" and after.carry_count == 0
    assert apply_checkin(t, [BlockOutcome(60, "done", finished_task=True)]).status == "done"
    assert apply_checkin(TaskState(60), [BlockOutcome(60, "done")]).status == "done"


def test_half_is_not_completed_and_only_the_rest_is_rescheduled():
    t = TaskState(remaining_minutes=60)
    after = apply_checkin(t, [BlockOutcome(60, "half", fraction_left=0.25)])
    assert after.status == "open"
    assert after.remaining_minutes == 15  # ¼ of the block left
    assert after.carry_count == 1
    no_idea = apply_checkin(t, [BlockOutcome(60, "half", fraction_left=None)])
    assert no_idea.remaining_minutes == 30  # "no idea" = ½


def test_half_on_a_multi_block_task():
    t = TaskState(remaining_minutes=120)  # two blocks of 60 planned
    after = apply_checkin(t, [BlockOutcome(60, "half", fraction_left=0.5)])
    assert after.remaining_minutes == 90  # 30 done


def test_half_can_never_complete_a_task():
    after = apply_checkin(TaskState(remaining_minutes=20), [BlockOutcome(60, "half", fraction_left=0.0)])
    assert after.status == "open" and after.remaining_minutes > 0


def test_not_done_keeps_minutes_and_carries():
    after = apply_checkin(TaskState(45, carry_count=1), [BlockOutcome(45, "missed")])
    assert after.remaining_minutes == 45 and after.carry_count == 2 and not after.needs_decision


def test_carry_once_per_check_in_even_with_two_blocks():
    after = apply_checkin(TaskState(120), [BlockOutcome(60, "missed"), BlockOutcome(60, "half")])
    assert after.carry_count == 1


def test_anti_snowball_at_third_carry():
    after = apply_checkin(TaskState(45, carry_count=2), [BlockOutcome(45, "missed")])
    assert after.carry_count == 3 and after.needs_decision


def test_weekly_tasks_do_not_snowball_and_gym_half_counts():
    after = apply_checkin(TaskState(30, carry_count=2), [BlockOutcome(30, "missed")], weekly_task=True)
    assert after.carry_count == 2 and not after.needs_decision
    gym = apply_checkin(TaskState(90), [BlockOutcome(90, "half")], weekly_task=True, half_counts_as_done=True)
    assert gym.status == "done"


def test_drop():
    assert apply_checkin(TaskState(60), [BlockOutcome(60, "dropped")]).status == "dropped"


# --- re-plan ---------------------------------------------------------------------------
def _week_windows():
    return [win(d, "19:30", "22:30") for d in DAYS]


def test_replan_puts_carried_minutes_in_free_time_and_never_on_fixed():
    fixed = [busy(DAYS[1], "19:30", "21:00", "personal", "Dinner with friends")]
    carried = [WorkItem("task:1", "DM", 45, 5.0, task_id=1)]
    res = replan(carried, [], _week_windows(), fixed, cfg(), DAYS, at(DAYS[1], "08:00"), at(DAYS[6], "23:59"))
    assert len(res.new_blocks) == 1
    b = res.new_blocks[0]
    assert not (b.start < fixed[0].end and fixed[0].start < b.end)
    assert res.changes[0].action == "add"
    assert "DM 45 min →" in res.changes[0].describe()


def test_replan_pushes_out_lowest_scored_block_when_full():
    # Only Tuesday evening is left this week, and it's full with a low-priority block.
    windows = [win(DAYS[1], "19:30", "20:30")]
    low = PlacedBlock("task:2", "C++", at(DAYS[1], "19:30"), at(DAYS[1], "20:30"), task_id=2, score=1.0, block_id=20)
    carried = [WorkItem("task:1", "DM Physique", 60, 6.0, task_id=1)]
    res = replan(carried, [low], windows, [], cfg(), DAYS, at(DAYS[1], "08:00"), at(DAYS[6], "23:59"))
    assert 20 in res.removed_block_ids
    assert [b.title for b in res.new_blocks] == ["DM Physique"]
    assert any(c.action == "queue" and c.title == "C++" for c in res.changes)  # C++ -> next week


def test_replan_moves_pushed_block_if_room_elsewhere():
    windows = [win(DAYS[1], "19:30", "20:30"), win(DAYS[2], "19:30", "20:30")]
    low = PlacedBlock("task:2", "C++", at(DAYS[1], "19:30"), at(DAYS[1], "20:30"), task_id=2, score=1.0, block_id=20)
    carried = [WorkItem("task:1", "DM", 60, 6.0, task_id=1, deadline=at(DAYS[2], "00:00"))]
    res = replan(carried, [low], windows, [], cfg(), DAYS, at(DAYS[1], "08:00"), at(DAYS[6], "23:59"))
    assert res.moved and res.moved[0][0] == 20
    assert res.moved[0][1].start == at(DAYS[2], "19:30")


def test_replan_never_pushes_pinned_or_higher_scored_blocks():
    windows = [win(DAYS[1], "19:30", "20:30")]
    pinned = PlacedBlock("task:2", "Pinned", at(DAYS[1], "19:30"), at(DAYS[1], "20:30"), task_id=2, score=0.1,
                         block_id=20, locked=True)
    res = replan([WorkItem("task:1", "DM", 60, 9.0, task_id=1)], [pinned], windows, [], cfg(), DAYS,
                 at(DAYS[1], "08:00"), at(DAYS[6], "23:59"))
    assert not res.removed_block_ids and not res.new_blocks
    assert res.queued and res.queued[0].title == "DM"


def test_replan_removes_obsolete_blocks_and_reports_day_loads():
    b = PlacedBlock("task:3", "Finished task", at(DAYS[2], "19:30"), at(DAYS[2], "20:30"), task_id=3, block_id=30)
    res = replan([], [b], _week_windows(), [], cfg(), DAYS, at(DAYS[1], "08:00"), at(DAYS[6], "23:59"),
                 obsolete_block_ids=[30])
    assert res.removed_block_ids == [30]
    assert any("now 0 min" in line for line in res.day_lines())


def test_extras_only_fill_free_time():
    windows = [win(DAYS[1], "19:30", "20:30")]
    low = PlacedBlock("task:2", "C++", at(DAYS[1], "19:30"), at(DAYS[1], "20:30"), task_id=2, score=1.0, block_id=20)
    res = replan([], [low], windows, [], cfg(), DAYS, at(DAYS[1], "08:00"), at(DAYS[6], "23:59"),
                 extras=[WorkItem("task:5", "New task", 60, 9.0, task_id=5)])
    assert not res.removed_block_ids  # extras never push anything
