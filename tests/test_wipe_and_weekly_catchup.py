"""The user's follow-up: mail text is kept only until Claude has read it; a missed Sunday planning run
happens when the Mac wakes up."""

from __future__ import annotations

import json
from datetime import date, time, timedelta

from planner.db import session_scope
from planner.models import EmailItem, ThinkRun
from planner.services import mailstore
from planner.terminal import think
from planner.timeutil import local_dt

SUN, MON, TUE = date(2026, 12, 13), date(2026, 12, 14), date(2026, 12, 15)
TIMES, WEEKLY = ["07:15", "19:00"], "Sun 18:30"


def at(d, hhmm):
    h, m = map(int, hhmm.split(":"))
    return local_dt(d, time(h, m))


def fake(tmp_path, monkeypatch, status_ok=True):
    out = {"type": "result", "is_error": not status_ok, "result": json.dumps({"summary": ["a"]}) if status_ok else "usage limit reached",
           "session_id": "s"}
    f = tmp_path / "claude"
    f.write_text(f"#!/bin/sh\ncat > /dev/null\necho '{json.dumps(out)}'\n" + ("" if status_ok else "exit 1\n"))
    f.chmod(0o755)
    monkeypatch.setenv("CLAUDE_BIN", str(f))


def _mail(s, mid, created, inbox=False):
    s.add(EmailItem(message_id=mid, sender="a@x.fr", subject=mid, body="texte", snippet="extrait",
                    status="new" if inbox else "ignored", created_at=created, received_at=created))


# ---------------------------------------------------------------- mail text wiped once Claude read it
def test_text_wiped_after_a_run_that_read_it(db_path, tmp_path, monkeypatch):
    fake(tmp_path, monkeypatch)
    n = at(TUE, "19:05")
    with session_scope(db_path) as s:
        _mail(s, "<old>", n - timedelta(hours=2))
        _mail(s, "<inbox>", n - timedelta(hours=2), inbox=True)
        _mail(s, "<later>", n + timedelta(minutes=1))  # arrived during the run: not read yet
    think.execute("evening", target=str(db_path), now_dt=n)
    with session_scope(db_path) as s:
        m = {e.message_id: e for e in s.query(EmailItem)}
        assert m["<old>"].body == "" and m["<old>"].snippet == "" and m["<old>"].subject == "<old>"
        assert m["<inbox>"].body == "" and m["<inbox>"].snippet == "extrait"  # the Inbox keeps its short extract
        assert m["<later>"].body == "texte"


def test_text_kept_when_claude_could_not_run(db_path, tmp_path, monkeypatch):
    fake(tmp_path, monkeypatch, status_ok=False)
    n = at(TUE, "19:05")
    with session_scope(db_path) as s:
        _mail(s, "<old>", n - timedelta(hours=2))
    think.execute("evening", target=str(db_path), now_dt=n)
    with session_scope(db_path) as s:
        assert s.query(EmailItem).one().body == "texte"


def test_never_kept_more_than_a_day(session):
    n = at(TUE, "12:00")
    _mail(session, "<a>", n - timedelta(hours=25))
    _mail(session, "<b>", n - timedelta(hours=23))
    session.flush()
    assert mailstore.purge_old_bodies(session, n) == 1
    assert {e.message_id: e.body for e in session.query(EmailItem)} == {"<a>": "", "<b>": "texte"}


def test_mail_show_after_wipe_says_so(db_path):
    import contextlib
    import io

    from planner import cli

    with session_scope(db_path) as s:
        s.add(EmailItem(message_id="<w>", sender="a@x.fr", subject="S", body="", body_purged=True))
    with session_scope(db_path) as s:
        eid = s.query(EmailItem).one().id
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        cli.main(["--db", str(db_path), "mail", "show", str(eid)])
    out = json.loads(buf.getvalue())
    assert out["mail"]["body"] == "" and "no longer kept" in out["mail"]["note"]


# ---------------------------------------------------------------- missed Sunday run: when the Mac wakes
def test_weekly_runs_on_wake_after_missing_sunday():
    assert think.weekly_due(at(MON, "08:10"), WEEKLY, None) is True
    assert think.weekly_due(at(MON, "08:10"), WEEKLY, at(SUN, "18:31")) is False  # it ran on Sunday
    assert think.weekly_due(at(SUN, "12:00"), WEEKLY, None) is False  # not yet
    assert think.weekly_due(at(TUE, "00:30"), WEEKLY, None) is False  # too late: the week is under way


def test_maybe_think_prefers_the_missed_weekly(session):
    assert think.maybe_think(session, at(MON, "08:10")) == "weekly"


def test_weekly_counts_as_that_mornings_run(session):
    session.add(ThinkRun(kind="weekly", status="ok", started_at=at(MON, "08:10")))
    session.flush()
    assert think.maybe_think(session, at(MON, "10:30")) is None  # no extra morning run after it
    assert think.maybe_think(session, at(MON, "19:05")) == "evening"


def test_planned_week_is_the_one_after_the_slot():
    assert think.planned_week(at(SUN, "18:35"), WEEKLY) == MON
    assert think.planned_week(at(MON, "08:10"), WEEKLY) == MON  # caught up on Monday: still this week
