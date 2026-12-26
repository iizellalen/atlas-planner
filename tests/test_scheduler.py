"""Greedy scheduler rules: fixed events never move, caps, buffers, chunks, deadlines, DST."""

from datetime import date, time, timedelta

from conftest import MON, at, busy, cfg, local, win

from planner.engine.scheduler_greedy import schedule
from planner.engine.types import PlacedBlock, WeeklySlot, WorkItem
from planner.timeutil import local_date, minutes_between

TUE = MON + timedelta(days=1)
WED = MON + timedelta(days=2)
SAT = MON + timedelta(days=5)


def item(key="a", minutes=60, score=1.0, **kw) -> WorkItem:
    return WorkItem(key=key, title=key, minutes=minutes, score=score, task_id=1, **kw)


def evenings(*days):
    return [win(d, "19:30", "22:30") for d in days]


def overlaps(a_start, a_end, b_start, b_end):
    return a_start < b_end and b_start < a_end


def test_fixed_events_are_never_overlapped_and_keep_a_buffer():
    fixed = [busy(MON, "20:00", "21:00", "personal", "Date night")]
    res = schedule([item(minutes=150)], evenings(MON), fixed, cfg())
    assert res.blocks
    for b in res.blocks:
        for f in fixed:
            assert not overlaps(b.start, b.end, f.start, f.end)
            gap = min(abs(minutes_between(b.end, f.start)), abs(minutes_between(f.end, b.start)))
            assert gap >= 10


def test_daily_capacity_cap_is_respected():
    c = cfg(daily_cap_min={0: 60, 1: 60})
    res = schedule([item(minutes=300)], evenings(MON, TUE), [], c, days=[MON, TUE])
    assert res.day_load[MON] <= 60 and res.day_load[TUE] <= 60
    assert sum(b.minutes for b in res.blocks) == 120
    assert any("next-week queue" in w for w in res.warnings)


def test_ten_minute_buffer_between_blocks():
    res = schedule([item("a", 60, 2), item("b", 60, 1)], evenings(MON), [], cfg())
    a, b = sorted(res.blocks, key=lambda x: x.start)[:2]
    assert minutes_between(a.end, b.start) >= 10


def test_home_buffer_after_last_class():
    # class ends 18:00 -> commute 30 + home buffer 15 -> first block ≥ 18:45
    res = schedule([item()], [win(MON, "18:00", "22:00")], [busy(MON, "16:00", "18:00")], cfg())
    assert local(res.blocks[0].start).time() >= time(18, 45)


def test_balanced_chunks_with_max_block_and_min_chunk():
    days = [MON + timedelta(days=i) for i in range(3)]
    res = schedule([item(minutes=130)], evenings(*days), [], cfg(max_block_min=60, min_chunk_min=20), days=days)
    sizes = sorted(b.minutes for b in res.blocks)
    assert sum(sizes) == 130
    assert max(sizes) <= 60 and min(sizes) >= 20
    assert sizes == [40, 45, 45]


def test_one_chunk_per_day_when_possible():
    res = schedule([item(minutes=120)], evenings(MON, TUE), [], cfg(), days=[MON, TUE])
    assert {local_date(b.start) for b in res.blocks} == {MON, TUE}


def test_deadline_respected_and_overload_warning():
    deadline = at(TUE, "00:00")  # must be finished by end of Monday
    res = schedule([item(minutes=300, deadline=deadline)], evenings(MON, TUE), [], cfg(), days=[MON, TUE])
    assert all(b.end <= deadline for b in res.blocks)
    assert res.unplaced and res.unplaced[0].reason == "deadline"
    assert any(w.startswith("Overload") for w in res.warnings)


def test_higher_score_gets_the_slot():
    res = schedule([item("low", 60, 1.0), item("high", 60, 5.0)], [win(MON, "19:30", "20:30")], [], cfg())
    assert [b.key for b in res.blocks] == ["high"]
    assert res.unplaced[0].key == "low"


def test_exact_start_backlog_slot():
    start = at(TUE, "21:45")
    res = schedule([item(minutes=30, exact_start=start)], evenings(MON, TUE), [], cfg(), days=[MON, TUE])
    assert res.blocks[0].start == start and res.blocks[0].minutes == 30


def test_high_energy_window_first_on_same_day():
    wins = [win(SAT, "09:30", "12:30", "high"), win(SAT, "14:00", "18:00", "medium")]
    res = schedule([item()], wins, [], cfg(), days=[SAT])
    assert local(res.blocks[0].start).time() == time(9, 30)


def test_preferred_then_fallback_and_forbidden_slots():
    pref = WeeklySlot(SAT.weekday(), time(9, 30), time(10, 0))  # only 30 min
    forbidden = WeeklySlot(SAT.weekday(), time(14, 0), time(15, 0))
    wins = [win(SAT, "09:30", "12:30", "high"), win(SAT, "14:00", "18:00", "medium")]
    it = item(minutes=90, preferred_slots=[pref], forbidden_slots=[forbidden], max_block=45)
    res = schedule([it], wins, [], cfg(), days=[SAT])
    starts = sorted(local(b.start).time() for b in res.blocks)
    assert starts[0] == time(9, 30)  # preferred slot used first
    for b in res.blocks:  # forbidden never used
        s, e = local(b.start).time(), local(b.end).time()
        assert not (s < time(15, 0) and time(14, 0) < e)


def test_committed_blocks_keep_their_place_and_count_toward_cap():
    existing = PlacedBlock("x", "existing", at(MON, "19:30"), at(MON, "21:00"), task_id=9)
    res = schedule([item(minutes=120)], evenings(MON), [], cfg(), committed=[existing], days=[MON])
    assert res.day_load[MON] <= 150
    for b in res.blocks:
        assert not overlaps(b.start, b.end, existing.start, existing.end)


def test_dst_week_keeps_local_times():
    # DST ends Sunday 25 Oct 2026 at 03:00 -> 02:00. Sat is UTC+2, Sun is UTC+1.
    sat, sun = date(2026, 10, 24), date(2026, 10, 25)
    wins = [win(sat, "10:00", "11:00", "high"), win(sun, "10:00", "11:00", "high")]
    res = schedule([item(minutes=120, max_block=60)], wins, [], cfg(), days=[sat, sun])
    assert len(res.blocks) == 2
    for b in res.blocks:
        assert local(b.start).time() == time(10, 0)
        assert b.minutes == 60
    utc_hours = sorted(b.start.hour for b in res.blocks)
    assert utc_hours == [8, 9]  # 10:00 CEST = 08:00Z, 10:00 CET = 09:00Z


def test_horizon_start_skips_the_past():
    res = schedule([item()], evenings(MON, TUE), [], cfg(), days=[MON, TUE], horizon_start=at(MON, "23:00"))
    assert all(local_date(b.start) == TUE for b in res.blocks)


def test_prefers_a_spot_where_the_whole_chunk_fits():
    # 20 free minutes in the high window, 4 h free in the afternoon -> take the afternoon
    wins = [win(SAT, "09:30", "12:30", "high"), win(SAT, "14:00", "18:00", "medium")]
    fixed = [busy(SAT, "09:30", "11:50", "personal")]
    res = schedule([item(minutes=60)], wins, fixed, cfg(), days=[SAT])
    assert len(res.blocks) == 1 and res.blocks[0].minutes == 60
    assert local(res.blocks[0].start).time() == time(14, 0)
