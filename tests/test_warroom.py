"""Exam war room: the rules, topics, past papers, page, Desk card and CLI."""

from __future__ import annotations

import json
from datetime import date, time, timedelta

import pytest
from sqlalchemy import select

from planner import cli
from planner.db import session_scope
from planner.models import Block, Exam, PastPaper, Task, Topic
from planner.services import warroom as w
from planner.timeutil import local_date, local_dt, now, today

from tests.test_web import client, demo_db  # noqa: F401  (fixtures)

NOW = local_dt(date(2026, 12, 23), time(12))


def exam(s, subject="Physique", day=date(2027, 1, 22), coef=1.0, **kw):
    ex = Exam(title=f"FIMI:2:S1::{subject}:EV::N #003 EFS", subject=subject, date=local_dt(day, time(8)),
              coefficient=coef, status="confirmed", **kw)
    s.add(ex)
    s.flush()
    return ex


@pytest.fixture()
def ex_id(demo_db):  # noqa: F811
    """One exam in 20 days, the only coming one of the demo database."""
    with session_scope(demo_db) as s:
        for e in s.scalars(select(Exam)):
            e.status = "ignored"
        return exam(s, day=today() + timedelta(days=20)).id


# ---------------------------------------------------------------- rules
@pytest.mark.parametrize("args,kind", [
    ((0, 0, [("2025", False)], None), "topics"),
    ((3, 1, [], "Optique"), "rate"),
    ((3, 0, [], "Optique"), "paper_add"),
    ((3, 0, [("2023", True), ("2024", False), ("2025", False)], "Optique"), "paper_do"),
    ((3, 0, [("2023", True)], "Optique"), "revise"),
])
def test_next_step(args, kind):
    got, text = w.next_step(*args)
    assert got == kind
    if kind == "paper_do":
        assert "2024" in text
    if kind == "revise":
        assert "Optique" in text


def test_stakes_and_readiness():
    base = w.stakes(1, 0, 30)
    assert w.stakes(2, 0, 30) > base and w.stakes(1, 0, 10) > base and w.stakes(1, 0.8, 30) < base
    assert w.stakes(1, 1, 0) > 0
    assert w.coverage([], 0, 0) == 0 and w.coverage([5, 5], 2, 2) == 1
    assert w.readiness([], 0, 0, 0, 0) == "0 topics, 0 papers: not started"
    assert w.readiness([2, 3], 2, 0, 1, 0) == "2 topics (average 2.5/5), 0 of 1 paper done: no work done yet"
    assert w.readiness([2], 1, 1, 2, 90) == "1 topic (average 2.0/5), 1 of 2 papers done, 1h30 revised"


# ---------------------------------------------------------------- service
def test_overview(session):
    assert w.overview(session, NOW) == {"cards": [], "header": "", "start": None}
    a, b = exam(session), exam(session, "Maths", date(2027, 1, 29), coef=3)
    exam(session, "Chimie", date(2026, 12, 1))  # past
    t = Task(title="Révision", category="revision", exam_id=a.id, source_ref=f"weekly:{a.id}:2026-12-21:wd")
    session.add(t)
    session.flush()
    for d, kw in [(21, dict(state="approved", result="done", actual_minutes=50)),
                  (22, dict(state="approved", result="missed")),
                  (24, dict(state="approved")), (25, dict(state="proposed"))]:
        st = local_dt(date(2026, 12, d), time(10))
        session.add(Block(task_id=t.id, start=st, end=st + timedelta(minutes=60), **kw))
    session.flush()
    v = w.overview(session, NOW)
    assert [c["name"] for c in v["cards"]] == ["Physique", "Maths"]
    assert v["header"] == "First exam in 30 days · 2 exams in 8 days"
    assert (v["cards"][0]["minutes_done"], v["cards"][0]["minutes_planned"]) == (50, 60)
    assert v["start"]["ex"].id == b.id and v["start"]["reason"] == "coefficient 3, nothing covered yet, in 37 days"
    assert w.desk_card(session, NOW)["start"]["ex"].id == b.id
    assert w.desk_card(session, NOW - timedelta(days=6)) is None  # 36 days before


def test_add_topics(session):
    ex = exam(session)
    ex.topics += [Topic(name="Optique", confidence=4),
                  Topic(name="Ondes", status="proposed", rated=False, source="email"),
                  Topic(name="Gaz", status="rejected")]
    session.flush()
    assert w.add_topics(session, ex.id, "OPTIQUE\n- Induction\n\n induction \nondes\ngaz", 2) == (3, 0)
    assert {t.name: (t.status, t.rated, t.confidence) for t in ex.topics} == {
        "Optique": ("kept", True, 4), "Ondes": ("kept", True, 2), "Gaz": ("kept", True, 2),
        "Induction": ("kept", True, 2)}
    assert w.add_topics(session, ex.id, "\n".join(f"T{i}" for i in range(40)), 3) == (26, 14)
    for bad in [("", 3), ("x", 0), ("x", 6)]:
        with pytest.raises(ValueError):
            w.add_topics(session, ex.id, *bad)
    with pytest.raises(ValueError):
        w.add_topics(session, 999, "x", 3)


def test_papers(session):
    ex = exam(session)
    p = w.add_paper(session, ex.id, " Physique  2025 ", "https://moodle.example/p.pdf")
    for title, link in [("", ""), ("x", "javascript:alert(1)"), ("x", "https://"), ("x", "file:///etc"),
                        ("PHYSIQUE 2025", "")]:
        with pytest.raises(ValueError):
            w.add_paper(session, ex.id, title, link)
    assert w.parse_score("12,5") == 12.5 and w.parse_score(" ") is None
    for bad in ["21", "-1", "nan", "abc"]:
        with pytest.raises(ValueError):
            w.parse_score(bad)
    t, new = w.plan_paper(session, p.id, NOW)
    assert new and (t.title, t.category, t.exam_id) == ("Annale Physique 2025", "revision", ex.id)
    assert t.est_minutes == 120 and not t.blocks
    assert local_date(t.deadline) == date(2027, 1, 21)
    assert w.plan_paper(session, p.id, NOW) == (t, False)
    assert w.paper_done(session, p.id, 12.5, NOW).score == 12.5
    with pytest.raises(ValueError):
        w.plan_paper(session, p.id, NOW)
    assert w.paper_undo(session, p.id).done_at is None and p.score is None
    w.remove_paper(session, p.id)
    session.flush()
    assert session.get(PastPaper, p.id) is None and t.status == "open"
    assert w.plan_paper(session, w.add_paper(session, ex.id, "2024").id, NOW)[0].title == "Annale Physique 2024"
    with pytest.raises(ValueError):
        w.plan_paper(session, w.add_paper(session, ex.id, "2023").id, local_dt(date(2027, 1, 22), time(7)))


def test_revise_step_offers_a_task_he_can_start_now(session):
    ex = exam(session)
    w.add_topics(session, ex.id, "Optique\nOndes", 3)
    w.rate(session, ex.topics[1].id, 1)
    w.paper_done(session, w.add_paper(session, ex.id, "2025").id)
    later = Task(title="later", category="revision", exam_id=ex.id, not_before=NOW + timedelta(days=2))
    ok = Task(title="now", category="revision", exam_id=ex.id)
    session.add_all([later, ok])
    session.flush()
    c = w.overview(session, NOW)["start"]
    assert c["step_text"] == "Revise your weakest topic: Ondes" and c["start_task"] is ok


# ---------------------------------------------------------------- web
def test_page_flow(client, demo_db, ex_id):  # noqa: F811
    r = client.get("/warroom")
    assert r.status_code == 200 and "First exam in 20 days" in r.text and "Type the topics" in r.text
    card = client.get("/warroom/card").text
    assert "Start here: Physique" in card and "<html" not in card and f"#exam-{ex_id}" in card

    r = client.post(f"/warroom/exam/{ex_id}/topics", data={"topics": "Optique\n<b>Ondes</b>", "confidence": "2"})
    assert "2 topic(s) added" in r.text and "<b>Ondes" not in r.text and "Add one past paper" in r.text
    with session_scope(demo_db) as s:
        tid = s.scalars(select(Topic.id).where(Topic.exam_id == ex_id)).first()
    assert "Optique 5/5" in client.post(f"/warroom/topic/{tid}", data={"confidence": "5"}).text
    assert "Confidence is 1" in client.post(f"/warroom/topic/{tid}", data={"confidence": "9"}).text

    r = client.post(f"/warroom/exam/{ex_id}/papers", data={"title": "2025", "link": "javascript:alert(1)"})
    assert "must start with http" in r.text and "javascript:" not in r.text
    r = client.post(f"/warroom/exam/{ex_id}/papers", data={"title": "2025", "link": "https://x.example/a"})
    assert "Do “2025”" in r.text and "https://x.example/a" in r.text
    with session_scope(demo_db) as s:
        pid = s.scalars(select(PastPaper.id)).one()
    assert "In your tasks" in client.post(f"/warroom/paper/{pid}/plan").text
    r = client.post(f"/warroom/paper/{pid}/done", data={"score": "12,5"})
    assert "12.5/20" in r.text and "Revise your weakest topic: &lt;b&gt;Ondes" in r.text
    assert "Do “2025”" in client.post(f"/warroom/paper/{pid}/undo").text
    assert "Unknown action" in client.post(f"/warroom/paper/{pid}/zap").text
    assert "Removed “2025”" in client.post(f"/warroom/paper/{pid}/remove").text
    assert "No past paper" in client.post(f"/warroom/paper/{pid}/done").text
    with session_scope(demo_db) as s:
        t = s.scalars(select(Task).where(Task.title == "Annale Physique 2025")).one()
        assert not t.blocks and t.exam_id == ex_id


def test_no_exam(client, demo_db, ex_id):  # noqa: F811
    with session_scope(demo_db) as s:
        s.get(Exam, ex_id).date = now() - timedelta(days=1)
    assert "No confirmed exam" in client.get("/warroom").text
    assert client.get("/warroom/card").text == ""


# ---------------------------------------------------------------- CLI
def test_cli(demo_db, ex_id, capsys):  # noqa: F811
    def run(*argv):
        code = cli.main(["--db", str(demo_db), "warroom", *argv])
        return code, json.loads(capsys.readouterr().out)

    code, out = run()
    assert code == 0 and out["start_here"]["exam_id"] == ex_id and out["exams"][0]["readiness"].endswith("not started")
    code, out = run("add-paper", str(ex_id), "2025", "--link", "https://x.example")
    assert code == 0
    pid = str(out["paper"]["id"])
    assert run("paper-done", pid, "--score", "12.5")[1]["paper"] == {
        "id": int(pid), "title": "2025", "link": "https://x.example", "done": True, "score": 12.5}
    assert run("paper-done", pid, "--score", "25")[0] == 1
    assert run("add-paper", "9999", "x")[0] == 1
