"""Phase 2 pure rules: templates, crunch, campus windows, sleep, gym splits, habits,
motivated/overwhelmed choices, nudge escalation, Apple write planning."""

from __future__ import annotations

from datetime import date, time, timedelta

from conftest import MON, at, busy, cfg, local, win

from planner.engine import campus, crunch, habits, now_mode, week_templates
from planner.engine.gym import assign_splits
from planner.engine.scheduler_greedy import schedule
from planner.engine.types import PlacedBlock, WorkItem
from planner.jobs import catchup
from planner.sync.base import ItemSpec
from planner.sync.plan import Desired, LinkInfo, fingerprint, plan_ops


# ---------------------------------------------------------------- week templates
def test_template_overrides_only_what_it_mentions():
    base = {str(i): 150 for i in range(7)}
    exam = week_templates.resolve("exam")
    caps = week_templates.apply_caps(base, exam)
    assert caps["0"] == 180 and caps["5"] == 300
    assert week_templates.apply_caps(base, week_templates.resolve("normal")) == base
    assert week_templates.apply_caps(base, {"daily_cap_min": {"2": 60}})["1"] == 150
    assert week_templates.suggest(True) == "exam" and week_templates.suggest(False) == "normal"


# ---------------------------------------------------------------- crunch
def test_crunch_is_the_five_days_before_an_exam():
    exam = MON + timedelta(days=9)  # Wed of next week
    days = [MON + timedelta(days=i) for i in range(7)]
    cd = crunch.crunch_days([exam], days)
    assert sorted(cd) == [MON + timedelta(days=4), MON + timedelta(days=5), MON + timedelta(days=6)]  # Fri–Sun
    assert crunch.crunching_exams({7: exam}, days) == {7}
    assert crunch.crunching_exams({7: exam + timedelta(days=7)}, days) == set()
    assert crunch.revision_multiplier(7, {7}) == 2.0 and crunch.revision_multiplier(8, {7}) == 1.0
    assert crunch.pauses_course(2, True) and not crunch.pauses_course(3, True) and not crunch.pauses_course(1, False)


# ---------------------------------------------------------------- campus windows
def test_gap_finder_skips_lunch_and_short_gaps():
    b = [busy(MON, "08:00", "10:00"), busy(MON, "13:30", "15:30"), busy(MON, "15:45", "17:45")]
    ws = campus.gap_windows(b, min_gap_min=90, buffer_min=10)
    # 10:10–12:00 only (the part after lunch 13:15–13:20 is too short; 15:30–15:45 gap is too short)
    assert [(local(w.start).time(), local(w.end).time()) for w in ws] == [(time(10, 10), time(12, 0))]
    assert all(w.energy == "campus" for w in ws)


def test_library_window_only_on_early_finish_days():
    tue = MON + timedelta(days=1)
    b = [busy(MON, "08:00", "15:00"), busy(tue, "08:00", "18:00")]
    ws = campus.library_windows(b)
    assert len(ws) == 1 and local(ws[0].start).time() == time(15, 10) and local(ws[0].end).time() == time(16, 10)


def test_stay_on_campus_moves_the_home_buffer():
    """With a library window, a block can sit right after the last class (home buffer starts later)."""
    b = [busy(MON, "08:00", "15:00")]
    lib = campus.library_windows(b)
    item = WorkItem("t", "DM", 60, 5.0, task_id=1)
    without = schedule([item], lib, b, cfg(), days=[MON])
    # the 'getting home' buffer eats most of the library hour: at best a late crumb
    assert all(local(x.start).time() >= time(15, 45) and x.minutes < 60 for x in without.blocks)
    c = cfg()
    c.stay_until = campus.stay_until(lib)
    with_stay = schedule([item], lib, b, c, days=[MON])
    assert with_stay.blocks and local(with_stay.blocks[0].start).time() == time(15, 10)
    assert with_stay.blocks[0].minutes == 60


def test_sleep_backward_and_wind_down():
    usual = at(MON, "23:00")
    first = at(MON + timedelta(days=1), "08:00")
    bt = campus.sleep_backward_bedtime(usual, first, commute_min=30, morning_min=45, sleep_hours=8)
    assert local(bt).time() == time(22, 45)
    assert campus.sleep_backward_bedtime(usual, None) == usual
    late = campus.sleep_backward_bedtime(usual, at(MON + timedelta(days=1), "10:15"))
    assert late == usual  # never later than usual
    early = campus.sleep_backward_bedtime(usual, at(MON + timedelta(days=1), "06:00"))
    assert local(early).time() == time(21, 30)  # floor
    wd = campus.wind_down({MON: usual}, 30)
    assert local(wd[0].start).time() == time(22, 30) and wd[0].kind == "routine"


def test_after_gym_window():
    g = PlacedBlock("g", "Gym", at(MON, "17:00"), at(MON, "18:30"), kind="gym")
    w = campus.after_gym_windows([g])[0]
    assert local(w.start).time() == time(18, 40) and local(w.end).time() == time(19, 40)


# ---------------------------------------------------------------- gym splits
def test_gym_splits_follow_rotation_and_rest_rules():
    days = [MON, MON + timedelta(days=2), MON + timedelta(days=4)]
    assert assign_splits(days, ["Push", "Pull", "Legs"], 0) == dict(zip(days, ["Push", "Pull", "Legs"]))
    assert list(assign_splits(days, ["Push", "Pull", "Legs"], 1).values()) == ["Pull", "Legs", "Push"]  # continues
    # long TP on Saturday -> no legs on Friday (or Saturday)
    tp = {MON + timedelta(days=5)}
    labels = assign_splits(days, ["Push", "Pull", "Legs"], 0, long_tp_days=tp)
    assert labels[MON + timedelta(days=4)] != "Legs"
    # 2 splits, sessions on consecutive days: same split never < 48 h apart
    d2 = [MON, MON + timedelta(days=1), MON + timedelta(days=2)]
    l2 = assign_splits(d2, ["Upper", "Lower"], 0)
    assert l2[MON] != l2[MON + timedelta(days=1)]
    assert assign_splits([], ["Push"], 0) == {}


# ---------------------------------------------------------------- habits
def test_never_miss_twice_streaks():
    assert habits.streak([True, True, False, True]) == (3, True)  # one miss, repaired
    assert habits.streak([True, False, False, True]) == (1, False)  # two misses break it
    assert habits.streak([True, True, False]) == (2, False)  # one miss: not broken yet
    assert habits.streak([]) == (0, False)
    assert habits.never_miss_twice(["done", "missed"]) and not habits.never_miss_twice(["missed", "done"])
    assert not habits.never_miss_twice([None])


# ---------------------------------------------------------------- motivated / overwhelmed
def test_best_for_now_and_essentials():
    c = [now_mode.Candidate(1, "DM", 120, 9.0), now_mode.Candidate(2, "Rev", 45, 12.0, min_chunk=45),
         now_mode.Candidate(3, "Mail", 10, 3.0)]
    picks = now_mode.best_for_now(c, 30)
    assert [(p.task_id, m) for p, m in picks] == [(1, 30), (3, 10)]  # 45-min revision doesn't fit in 30
    assert now_mode.best_for_now(c, 60)[0][0].task_id == 2
    assert now_mode.essentials([(1, 3.0, False), (2, 9.0, False), (3, 5.0, False)]) == [2, 3]
    assert now_mode.essentials([(1, 3.0, True), (2, 9.0, False), (3, 5.0, False)], keep=2) == [1, 2]


# ---------------------------------------------------------------- nudge escalation
def test_capped_escalation():
    s, e = at(MON, "19:30"), at(MON, "20:30")
    f = catchup.nudge_attempt
    assert f(at(MON, "19:20"), s, e, 5, 0, False).action == "wait"
    assert f(at(MON, "19:26"), s, e, 5, 0, False).action == "send"  # ping 1
    assert f(at(MON, "19:35"), s, e, 5, 1, False).action == "wait"  # ping 2 only 10 min after start
    assert f(at(MON, "19:41"), s, e, 5, 1, False).action == "send"
    assert f(at(MON, "19:50"), s, e, 5, 2, False).action == "skip"  # never a 3rd
    assert f(at(MON, "19:41"), s, e, 5, 1, True).action == "skip"  # started
    snoozed = at(MON, "19:55")
    assert f(at(MON, "19:45"), s, e, 5, 1, False, snoozed_until=snoozed).action == "wait"
    assert f(at(MON, "19:56"), s, e, 5, 1, False, snoozed_until=snoozed).reason == "snoozed"
    late = at(MON, "22:50"), at(MON, "23:40")
    assert f(at(MON, "23:05"), *late, 5, 1, False).action == "skip"  # quiet hours
    assert f(at(MON, "20:31"), s, e, 5, 0, False).action == "skip"  # ended


# ---------------------------------------------------------------- Apple write planning
def test_plan_ops_create_update_archive():
    a = ItemSpec("DM", due=at(MON, "19:30"))
    b = ItemSpec("TD", due=at(MON, "20:30"))
    desired = [Desired("block:1", "reminder", a), Desired("block:2", "reminder", b)]
    links = {
        "reminder|block:1": LinkInfo("block:1", "reminder", "x1", fingerprint(a)),  # unchanged
        "reminder|block:3": LinkInfo("block:3", "reminder", "x3", "old"),  # gone from the plan
    }
    ops = plan_ops(desired, links)
    assert sorted((o.action, o.key) for o in ops) == [("archive", "block:3"), ("create", "block:2")]
    moved = ItemSpec("DM", due=at(MON, "21:00"))
    ops = plan_ops([Desired("block:1", "reminder", moved)], {"reminder|block:1": links["reminder|block:1"]})
    assert [(o.action, o.external_id) for o in ops] == [("update", "x1")]
    assert "Add reminder" in plan_ops([Desired("block:9", "reminder", a)], {})[0].describe()
    assert fingerprint(a) != fingerprint(ItemSpec("DM", due=at(MON, "19:30"), alarms=[at(MON, "19:20")]))


def test_window_helpers_ignore_non_class_busy():
    assert campus.gap_windows([busy(MON, "08:00", "10:00", kind="personal"), busy(MON, "13:00", "15:00", kind="personal")]) == []
    assert win(MON, "09:00", "10:00").energy == "medium"
    assert date.today()  # sanity
