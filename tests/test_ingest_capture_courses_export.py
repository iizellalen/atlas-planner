"""ICS import (ADE + personal), subject rules, quick capture, courses, .ics export."""

from datetime import date, time, timedelta

import icalendar
import pytest
from conftest import FIXTURES, local

from planner.engine.courses import (
    ModuleInfo,
    modules_for_week,
    on_track,
    progress,
    split_total,
    target_for_pace,
    weekly_minutes_for_target,
)
from planner.export.ics_export import ExportBlock, blocks_to_ics
from planner.ingest.ics_common import RawEvent, parse_ics
from planner.models import Event, Exam
from planner.quick_capture import parse_quick
from planner.services.imports import upsert_events
from planner.timeutil import local_dt

OCT = (date(2026, 10, 1), date(2026, 11, 30))


# --- ICS parsing ----------------------------------------------------------------------
def test_parse_ade_fixture_times_and_all_day():
    evs = parse_ics((FIXTURES / "ade_sample.ics").read_bytes(), *OCT)
    by_uid = {e.uid: e for e in evs}
    # UTC 'Z' times -> correct Paris local time before and after the DST change
    assert local(by_uid["ade-1@insa"].start).time() == time(8, 0)  # CEST
    assert local(by_uid["ade-2@insa"].start).time() == time(10, 15)  # CET
    assert local(by_uid["ade-6@insa"].start).time() == time(8, 0)  # TZID=Europe/Paris
    assert by_uid["ade-5@insa"].all_day


def test_personal_recurring_expanded_across_dst_and_cancelled_skipped():
    evs = parse_ics((FIXTURES / "personal_recurring.ics").read_bytes(), *OCT)
    calls = [e for e in evs if e.title == "Appel famille"]
    assert len(calls) == 3
    assert {local(e.start).time() for e in calls} == {time(19, 30)}
    assert len({e.uid for e in calls}) == 3  # one row per occurrence
    assert not any(e.title == "Cancelled thing" for e in evs)
    floating = next(e for e in evs if e.title == "Floating time event")
    assert local(floating.start).time() == time(20, 0)  # floating = Paris time


def test_upsert_subjects_exams_changes_and_cancellations(session, rules):
    data = (FIXTURES / "ade_sample.ics").read_bytes()
    res = upsert_events(session, "ade", parse_ics(data, *OCT), *OCT, rules)
    session.flush()
    assert res.added == 5  # the "Jour férié" is ignored by the rules
    assert res.exams_detected == 1
    subj = {e.title: e.subject for e in session.query(Event)}
    assert subj["MA-CM Analyse"] == "Maths"
    assert subj["PH-TD Mécanique du point"] == "Physique"
    assert subj["Réunion d'information promo"] == "Autre"
    assert "Réunion d'information promo" in res.unknown_titles
    exam = session.query(Exam).one()
    assert exam.status == "pending" and exam.subject == "Maths"

    # same feed again -> nothing changes
    again = upsert_events(session, "ade", parse_ics(data, *OCT), *OCT, rules)
    assert (again.added, again.updated, again.cancelled) == (0, 0, 0)

    # room change + one class removed
    raw = parse_ics(data, *OCT)
    raw = [e for e in raw if e.uid != "ade-4@insa"]
    raw[0] = RawEvent(raw[0].uid, raw[0].title, raw[0].start, raw[0].end, "NEW ROOM", "", False)
    third = upsert_events(session, "ade", raw, *OCT, rules)
    assert third.updated == 1 and third.cancelled == 1
    assert session.query(Event).filter_by(uid="ade-4@insa").one().status == "cancelled"


def test_subject_rules(rules):
    assert rules.subject("PH-TP Optique") == "Physique"
    assert rules.kind("PH-TP Optique") == "TP"
    assert rules.is_exam("DS Maths") and rules.is_exam("Partiel de chimie")
    assert not rules.is_exam("TDS Maths")  # word boundary
    assert rules.ignored("Jour férié")


# --- quick capture ------------------------------------------------------------------------
TODAY = date(2026, 11, 30)  # a Monday


def test_quick_capture_basic(rules):
    p = parse_quick("Physique DM due Fri ~2h", TODAY, rules)
    assert p.title == "Physique DM"
    assert p.subject == "Physique" and p.category == "homework"
    assert p.est_minutes == 120
    assert local(p.deadline).date() == date(2026, 12, 4)


def test_quick_capture_french(rules):
    p = parse_quick("TD maths ex 1-5 pour mardi 1h30 !!", TODAY, rules)
    assert p.est_minutes == 90 and p.priority == 4
    assert local(p.deadline).date() == date(2026, 12, 1)
    assert p.title == "TD maths ex 1-5"


def test_quick_capture_dates_and_relative(rules):
    assert local(parse_quick("rapport TP chimie le 12/12 3h", TODAY, rules).deadline).date() == date(2026, 12, 12)
    assert local(parse_quick("appeler la banque demain 15min", TODAY, rules).deadline).date() == date(2026, 12, 1)
    assert local(parse_quick("réviser optique by 5 déc", TODAY, rules).deadline).date() == date(2026, 12, 5)
    p = parse_quick("appeler la banque demain 15min p1", TODAY, rules)
    assert p.category == "admin" and p.est_minutes == 15 and p.priority == 4


def test_quick_capture_does_not_confuse_mon_with_monday(rules):
    p = parse_quick("finir mon DM de physique", TODAY, rules)
    assert p.deadline is None and p.est_minutes == 60


# --- courses ----------------------------------------------------------------------------------
def _mods(done_flags):
    return [ModuleInfo(i, i, f"M{i}", 60, d) for i, d in enumerate(done_flags)]


def test_pace_and_target_are_inverse():
    today = date(2026, 12, 1)
    assert weekly_minutes_for_target(600, today, today + timedelta(weeks=5)) == 120
    assert target_for_pace(600, today, 120) == today + timedelta(weeks=5)


def test_progress_on_track_and_modules_for_week():
    mods = _mods([True, True, False, False, False, False])
    assert progress(mods) == (120, 360, 1 / 3)
    start, target = date(2026, 11, 1), date(2026, 12, 31)
    ok, expected = on_track(mods, start, target, date(2026, 11, 21))
    assert ok and 0.3 < expected < 0.35
    assert on_track(mods, start, target, date(2026, 12, 20))[0] is False
    assert [m.title for m in modules_for_week(mods, 120)] == ["M2", "M3"]
    assert [m.title for m in modules_for_week(mods, 10)] == ["M2"]  # at least one


def test_split_total_is_balanced():
    parts = split_total(600, 45)
    assert sum(m for _, m in parts) == 600 and max(m for _, m in parts) - min(m for _, m in parts) <= 1


# --- ics export --------------------------------------------------------------------------------
def test_ics_export_has_alarm_and_stable_uid():
    st = local_dt(date(2026, 12, 3), time(20, 0))
    data = blocks_to_ics([ExportBlock(7, "DM Physique", st, st + timedelta(minutes=45), "Open the DM (1 min)")], 10)
    cal = icalendar.Calendar.from_ical(data)
    ev = next(c for c in cal.walk("VEVENT"))
    assert str(ev["UID"]) == "plannner-block-7@plannner.local"
    assert ev.decoded("DTSTART") == st
    alarm = next(c for c in ev.walk("VALARM"))
    assert alarm.decoded("TRIGGER") == timedelta(minutes=-10)
    assert "Open the DM" in str(alarm["DESCRIPTION"])


def test_ics_export_deadlines_have_absolute_alarms():
    """Deadline alarms live in Apple Calendar, so they ring even if the Mac is off."""
    from datetime import date

    from planner.export.ics_export import ExportDeadline, blocks_to_ics
    from planner.timeutil import local_dt

    due = local_dt(date(2026, 12, 4), time(23, 59))
    alarms = [local_dt(date(2026, 12, 3), time(18, 0)), local_dt(date(2026, 12, 4), time(8, 0))]
    cal = icalendar.Calendar.from_ical(blocks_to_ics([], deadlines=[ExportDeadline(7, "DM Physique", due, alarms)]))
    ev = cal.walk("VEVENT")[0]
    assert str(ev["UID"]) == "plannner-deadline-7@plannner.local" and "Due: DM Physique" in str(ev["SUMMARY"])
    triggers = sorted(a.decoded("TRIGGER") for a in ev.walk("VALARM"))
    assert triggers == sorted(a.astimezone(triggers[0].tzinfo) for a in alarms)


def test_download_error_never_shows_the_secret_link(tmp_path, monkeypatch):
    import requests

    from planner.ingest import ics_common

    url = "https://calendar.example/feed.ics?token=TOPSECRET"

    class Forbidden:
        content = b""

        def raise_for_status(self):
            raise requests.HTTPError(f"403 Client Error for url: {url}", response=type("R", (), {"status_code": 403})())

    def offline(*a, **k):
        raise requests.ConnectionError(f"Max retries exceeded with url: {url}")

    for get, expected in ((offline, "ConnectionError"), (lambda *a, **k: Forbidden(), "HTTP 403")):
        monkeypatch.setattr(ics_common.requests, "get", get)
        with pytest.raises(ics_common.FetchError) as err:
            ics_common.fetch(url, tmp_path / "none.ics")
        assert "TOPSECRET" not in str(err.value) and expected in str(err.value)
        assert err.value.__suppress_context__  # a traceback doesn't print it either
