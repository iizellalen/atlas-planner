"""Rejection debrief: counts, next fix, quick log, mails that may be a no, Claude's read. No internet, no Claude."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from planner import cli, settings
from planner.db import session_scope
from planner.models import Application, ApplicationNote, EmailItem, SecretaryAction, Task
from planner.services import debrief, mailstore, pipeline
from planner.terminal import ask, tools
from tests.test_web import client, demo_db  # noqa: F401  (fixtures)

NOW = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
DAY = date(2026, 12, 23)


def row(**kw) -> dict:
    return {"id": 1, "org": "X", "programme": "", "stage": "rejected", "deadline": None, "cv": "", "applied_on": None,
            "rejected_on": None, "stopped_at": "", "referral": None, "note": "", "rejected": True, **kw}


def fix(data):
    return debrief.next_fix(data, debrief.patterns(data), NOW)


# ---------------------------------------------------------------- patterns
def test_too_early_below_three():
    assert debrief.patterns([])["headline"] == "No rejection logged."
    p = debrief.patterns([row(stopped_at="screening")] * 2)
    assert p["early"] and "too early" in p["headline"] and p["lines"] == [] and p["focus"] == ""


def test_counts_cv_referral_days():
    data = [row(stopped_at="screening", cv="v1", referral=False, applied_on=date(2026, 12, 1), rejected_on=date(2026, 12, 6)),
            row(stopped_at="screening", cv="v1", referral=True, applied_on=date(2026, 12, 1), rejected_on=date(2026, 12, 13)),
            row(stopped_at="screening"),
            row(stage="applied", rejected=False, cv="v1", referral=False),
            row(stage="todo", rejected=False)]
    p = debrief.patterns(data)
    assert (p["rejections"], p["sent"], p["focus"]) == (3, 4, "screening")
    assert p["headline"].startswith("3 of 3 stopped at screening") and "not interview prep" in p["headline"]
    assert p["lines"] == ["3 of 3 stopped at screening", "CV “v1”: 2 rejected of 3 sent", "1 of 3: CV version not noted",
                          "With a referral: 1 rejected of 1 sent", "No referral noted: 1 rejected of 2 sent",
                          "5 to 12 days from applying to the no (2 of 3 with both dates)"]


@pytest.mark.parametrize("stops,focus,word", [
    (["test", "test", "screening"], "test", "Numerical"),
    (["interview", "final", "screening"], "interview", "Mock"),
    (["screening", "test", "interview"], "", "CV"),
    (["screening", "", ""], "", "CV"),  # 1 of 3 known is not "most"
])
def test_focus_and_fix(stops, focus, word):
    data = [row(stopped_at=x) for x in stops]
    assert debrief.patterns(data)["focus"] == focus
    f = fix(data)
    assert word in f["title"] and f["minutes"] <= 45 and (f["link"] == "/quant") == (focus == "test")


def test_fix_names_next_deadline_and_is_none_with_nothing_to_fix():
    f = fix([row(), row(org="Citadel", programme="Discover", stage="todo", rejected=False,
                        deadline=datetime(2027, 1, 25, 12, tzinfo=timezone.utc))])
    assert f["title"] == "Write a 1-page CV" and "Citadel (Discover), 25/01" in f["why"]
    assert fix([row(stage="applied", rejected=False, cv="v1")]) is None


# ---------------------------------------------------------------- notes + quick log
def test_log_creates_without_task_then_matches(session):
    s = session
    a, created = debrief.log_rejection(s, "Wells Fargo", "Spring Insight", date(2026, 12, 10), "screening", "v1", DAY)
    assert created and a.stage == "rejected" and a.task_id is None and not s.scalars(select(Task)).all()
    b, created = debrief.log_rejection(s, " wells  FARGO", "", None, "", "", DAY)
    assert b.id == a.id and not created
    n = s.scalars(select(ApplicationNote)).one()
    assert (n.rejected_on, n.stopped_at, n.cv_version) == (date(2026, 12, 10), "screening", "v1")  # nothing lost
    c, created = debrief.log_rejection(s, "Wells Fargo", "Summer", date(2026, 12, 11), "", "", DAY)
    assert created and c.id != a.id
    with pytest.raises(ValueError, match="Several"):
        debrief.log_rejection(s, "Wells Fargo", day=DAY)


def test_log_on_existing_never_changes_stage(session):
    a = pipeline.add_application(session, "BNP Paribas", "", None)
    pipeline.set_stage(session, a.id, "applied")
    b, created = debrief.log_rejection(session, "bnp paribas", "Global Markets", day=DAY)
    assert b.id == a.id and not created and a.stage == "applied" and a.programme == "Global Markets"
    assert debrief.rows(session)[0]["rejected"] is True


def test_bad_values(session):
    a = pipeline.add_application(session, "BNP", "", None)
    for kw in ({"stopped_at": "moon"}, {"rejected_on": DAY + timedelta(days=1)},
               {"applied_on": DAY, "rejected_on": DAY - timedelta(days=1)}):
        with pytest.raises(ValueError):
            debrief.save_note(session, a.id, day=DAY, **kw)
    with pytest.raises(ValueError):
        debrief.save_note(session, 999, day=DAY)
    with pytest.raises(ValueError):
        debrief.log_rejection(session, "  ", day=DAY)


def test_fix_task_once_with_undo(session):
    debrief.log_rejection(session, "BNP", day=DAY)
    t, created = debrief.add_fix(session, now_dt=NOW)
    assert created and t.est_minutes <= 45 and t.tiny_step
    assert debrief.add_fix(session, now_dt=NOW) == (t, False)
    assert session.scalars(select(SecretaryAction.kind)).all() == ["add_task"]


# ---------------------------------------------------------------- mail
def mail(s, i, sender, subject, snippet="", days=1, **kw):
    e = EmailItem(message_id=f"m{i}", sender=sender, subject=subject, snippet=snippet, body="SECRET BODY",
                  received_at=NOW - timedelta(days=days), **kw)
    s.add(e)
    s.flush()
    return e


def test_maybe_mails(session):
    s = session
    no = "Unfortunately we will not be moving forward with your application."
    a = mail(s, 1, "Wells Fargo Careers <x@wellsfargo.com>", "Your Spring Insight application", no, status="ignored")
    b = mail(s, 2, "BNP Paribas Recrutement <r@bnpparibas.com>", "Votre candidature",
             "Nous avons le regret de vous informer que votre candidature n’a pas été retenue.", days=3)
    c = mail(s, 3, "Rothschild & Co <x@rothschild.com>", "Update on your application", triage="newsletter", category="jobs")
    d = mail(s, 4, "Citi <x@citi.com>", "Application status", days=0)
    f = mail(s, 5, "Macquarie <x@macquarie.com>", "Spring week", no, days=5, triage="newsletter", category="jobs")
    mail(s, 6, "Old <x@old.com>", "Your application", no, days=61)
    mail(s, 7, "Hidden <x@hid.com>", "Your application", no, claude_can_read=False)
    g = mail(s, 8, "Blocked <x@blk.com>", "Your application", no)
    mailstore.block_sender(s, g.id)
    g.claude_can_read = True  # the sender block still wins
    mail(s, 9, "Citadel <x@citadel.com>", "Thank you for applying", "We have received your application.")
    mail(s, 10, "Scolarité INSA <x@insa-lyon.fr>", "Cours annulé", "Malheureusement le cours est annulé.")
    got = debrief.maybe_mails(s, [], NOW)
    assert [m["id"] for m in got] == [a.id, b.id, f.id, d.id] and c.id not in [m["id"] for m in got]
    assert set(got[0]) == {"id", "sender", "subject", "day"}
    debrief.log_rejection(s, "Wells Fargo", on=got[0]["day"], day=DAY)
    assert a.id not in [m["id"] for m in debrief.maybe_mails(s, debrief.rows(s), NOW)]
    assert debrief.prefill(s, b.id) == {"org": "BNP Paribas", "on": DAY - timedelta(days=3)}
    assert debrief.prefill(s, g.id) is None and debrief.prefill(s, 999) is None


@pytest.mark.parametrize("sender,org", [
    ("Wells Fargo Campus Recruiting <no-reply@wellsfargo.com>", "Wells Fargo"),
    ("noreply@rothschildandco.com", "Rothschildandco"),
    ("Workday <wellsfargo@myworkday.com>", "Wellsfargo"),
    ("Rothschild & Co <a@b.com>", "Rothschild & Co"),
    ("", ""),
])
def test_org_from_sender(sender, org):
    assert debrief.org_from_sender(sender) == org


# ---------------------------------------------------------------- Claude
def _answer(monkeypatch, text, ok=True):
    seen = []
    monkeypatch.setattr(tools, "run_json", lambda extra, prompt, *a, **k: seen.append(prompt) or
                        {"ok": ok, "text": text, "error": "" if ok else "down"})
    return seen


def test_execute_claude_and_fallback(db_path, monkeypatch, tmp_path):
    from planner import config

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    with session_scope(db_path) as s:
        debrief.log_rejection(s, "BNP", on=date(2026, 12, 10), day=DAY)
        mail(s, 1, "BNP", "Your application", "regret to inform MAILTEXT")
        assert debrief.request_read(s) and not debrief.request_read(s)  # one at a time
        assert debrief.read_state(s, datetime.now(timezone.utc) + timedelta(minutes=6))["status"] == "stale"
    seen = _answer(monkeypatch, json.dumps({"bullets": ["1 of 1 said no", "90% get rejected", 5, "b", "c", "d"],
                                            "fix": "Do the CV", "minutes": 400}))
    debrief.execute(0, db_path)
    with session_scope(db_path) as s:
        r = debrief.read_state(s)
        assert r["runner"] == "claude" and r["bullets"] == ["1 of 1 said no", "b", "c"] and r["minutes"] == 45
        assert debrief.add_fix(s, "claude")[0].title == "Do the CV"
    assert "BNP" in seen[0] and "MAILTEXT" not in seen[0] and "SECRET" not in seen[0]
    for text, ok in (("", False), ('{"bullets": "no"}', True), ("not json", True)):
        _answer(monkeypatch, text, ok)
        debrief.execute(0, db_path)
        with session_scope(db_path) as s:
            r = debrief.read_state(s)
            assert r["status"] == "done" and r["runner"] == "rules" and r["bullets"] and r["fix"]


# ---------------------------------------------------------------- pages + CLI
def test_page_flow(client, demo_db, monkeypatch):  # noqa: F811
    started = []
    monkeypatch.setattr(ask, "start", lambda *a: started.append(a))
    assert client.get("/debrief/card").text == ""
    r = client.post("/debrief/log", data={"org": "<b>Evil</b>", "on": "2026-12-10", "stopped_at": "screening"})
    assert r.status_code == 200 and "&lt;b&gt;Evil" in r.text and "<b>Evil</b>" not in r.text
    with session_scope(demo_db) as s:
        a = pipeline.add_application(s, "Rothschild", "Spring", None)
        a.stage = "applied"
        s.flush()
        app_id = a.id
    r = client.post(f"/debrief/apps/{app_id}", data={"cv": "v1", "rejected_on": "2026-12-12", "stopped_at": "test",
                                                     "referral": "1", "note": "hi"})
    assert "Set the stage to rejected" in r.text and '<option value="v1">' in r.text
    with session_scope(demo_db) as s:
        assert s.get(Application, app_id).stage == "applied"
    client.post(f"/debrief/apps/{app_id}/rejected")
    with session_scope(demo_db) as s:
        assert s.get(Application, app_id).stage == "rejected"
        before = s.scalar(select(func.count(Task.id)))
    client.post("/debrief/fix")
    assert "In your tasks" in client.post("/debrief/fix").text
    with session_scope(demo_db) as s:
        assert s.scalar(select(func.count(Task.id))) == before + 1
    assert 'hx-get="/debrief/read"' in client.post("/debrief/ask").text
    client.post("/debrief/ask")
    assert started == [("debrief", 0)]
    with session_scope(demo_db) as s:
        settings.set_kv(s, debrief.READ_KEY, {"status": "done", "at": NOW.isoformat(), "runner": "claude",
                                              "bullets": ["<i>x</i>"], "fix": "Do it", "minutes": 20})
    r = client.get("/debrief/read")
    assert "&lt;i&gt;x" in r.text and "hx-trigger" not in r.text and "<html" not in r.text
    assert client.get("/debrief?mail=abc&open=²").status_code == 200
    assert "before the application" in client.post(
        f"/debrief/apps/{app_id}", data={"applied_on": "2026-12-12", "rejected_on": "2026-12-01"}).text


def test_mail_prefills_form(client, demo_db):  # noqa: F811
    with session_scope(demo_db) as s:
        e = mail(s, 1, "Wells Fargo Careers <x@wf.com>", "Your application", "We regret to inform you")
        e.received_at = datetime.now(timezone.utc) - timedelta(days=2)
        mail_id = e.id
    page = client.get("/debrief").text
    assert "Maybe a rejection" in page and "regret to inform" not in page
    assert 'value="Wells Fargo"' in client.get(f"/debrief?mail={mail_id}").text


def test_cli(db_path, capsys):
    def run(*argv):
        code = cli.main(["--db", str(db_path), "debrief", *argv])
        return code, json.loads(capsys.readouterr().out)

    assert run()[1]["patterns"]["rejections"] == 0
    for org in ("Wells Fargo", "Rothschild & Co", "BNP Paribas"):
        code, out = run("log", org, "--programme", "Spring", "--on", "2026-12-10", "--stopped", "screening", "--cv", "v1")
        assert code == 0 and out["created"] and out["application"]["stage"] == "rejected"
    code, out = run()
    assert code == 0 and out["patterns"]["focus"] == "screening" and out["next_fix"]["minutes"] <= 45
    code, out = run("log", "X", "--on", "soon")
    assert code == 1 and out["ok"] is False
