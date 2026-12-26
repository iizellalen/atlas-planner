"""Exam topics from email / Moodle -> verify (keep / rename / reject) + rate -> revision.
Fake mails, fake LLM, demo data. No internet."""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from planner import cli, config, settings
from planner.db import session_scope
from planner.ingest.email_imap import RawMail
from planner.llm import adapter
from planner.models import Exam, Task, Topic
from planner.secretary.topics_extract import ExamRef, excerpt, extract, extract_rules, match_exam
from planner.services import catalog, demo, emails, imports, planning, topics
from planner.timeutil import local_date, local_dt, now, today

NOW = local_dt(today(), time(9, 0))


class FakeLLM:
    name = "fake"

    def __init__(self, answer):
        self.answer = answer

    def complete(self, prompt, system="", want_json=False):
        return self.answer


@pytest.fixture(autouse=True)
def _no_llm():
    adapter.set_llm(adapter.Off())
    yield
    adapter.set_llm(None)


@pytest.fixture()
def s(session):
    catalog.ensure_defaults(session)
    session.flush()
    return session


def _exam(s, subject="Physique", days=10) -> Exam:
    start = local_dt(today() + timedelta(days=days), time(10, 0))
    ex = catalog.add_manual_exam(s, f"DS {subject}", subject, start, start + timedelta(hours=2), 2)
    catalog.set_exam_status(s, ex.id, "confirmed")
    s.flush()
    return ex


def _mail(subject, body, sender="Prof <prof@insa-lyon.fr>", mid="<m1@insa-lyon.fr>"):
    return RawMail(mid, sender, subject, now() - timedelta(hours=1), body)


# ---------------------------------------------------------------- extraction (pure)
def test_extract_rules_sentence_bullets_and_nothing():
    assert extract_rules("Le DS portera sur les ondes, l'optique et la diffraction.") == ["Ondes", "Optique", "Diffraction"]
    assert extract_rules("Programme du partiel :\n- Séries de Fourier\n\n- Laplace\nMerci") == ["Séries de Fourier", "Laplace"]
    assert extract_rules("Le DS aura lieu en amphi C. Venez à l'heure.") == []


def test_llm_topics_must_appear_in_the_text():
    text = "Le partiel portera sur la thermodynamique et les gaz parfaits."
    adapter.set_llm(FakeLLM('{"topics": ["Thermodynamique", "Mécanique quantique", "Gaz parfaits"]}'))
    got, from_llm = extract("Partiel", text, use_llm=True)
    assert from_llm and got == ["Thermodynamique", "Gaz parfaits"]  # the invented one is dropped
    adapter.set_llm(FakeLLM("not json"))
    assert extract("Partiel", text, use_llm=True) == (["Thermodynamique", "Gaz parfaits"], False)  # rules


def test_match_exam_by_date_then_nearest_subject():
    base = datetime(2026, 12, 1, 9, 0, tzinfo=config.TZ)
    exams = [ExamRef(1, "Physique", base + timedelta(days=5)), ExamRef(2, "Physique", base + timedelta(days=20)),
             ExamRef(3, "Maths", base + timedelta(days=20))]
    assert match_exam(exams, "Physique", local_date(base + timedelta(days=20)), base) == 2
    assert match_exam(exams, "Physique", None, base) == 1
    assert match_exam(exams, "Chimie", None, base) is None
    assert match_exam(exams, "", local_date(base + timedelta(days=20)), base) in (2, 3)


def test_excerpt_never_returns_the_whole_mail():
    body = "Bonjour,\nLe DS aura lieu mardi.\nAu programme :\n- Optique\n" + "Blabla personnel. " * 100
    out = excerpt(body)
    assert "Optique" in out and "Blabla" not in out and len(out) <= 500


# ---------------------------------------------------------------- email / Moodle -> proposals
def test_email_creates_proposals_for_the_matching_exam(s):
    ex = _exam(s, "Physique")
    emails.process(s, [_mail("Physique : DS", f"Le DS du {local_date(ex.date):%d/%m} portera sur les ondes et l'optique.")])
    tps = [t for t in ex.topics]
    assert [t.name for t in tps] == ["Ondes", "Optique"]
    assert all(t.status == "proposed" and not t.rated and t.source == "email" for t in tps)
    # same mail again / other sender: nothing new
    emails.process(s, [_mail("Physique : DS", "portera sur les ondes", mid="<m2@insa-lyon.fr>"),
                       _mail("DS", "portera sur la magie noire", sender="x@gmail.com", mid="<m3@x>")])
    assert len(ex.topics) == 2


def test_rejected_topic_is_never_proposed_again(s):
    ex = _exam(s)
    t = topics.propose(s, ex.id, ["Ondes"], "email")[0]
    topics.reject(s, t.id)
    assert topics.propose(s, ex.id, ["ondes", "Optique"], "email")[0].name == "Optique"


def test_moodle_exam_description_gives_proposals(s):
    ex = _exam(s, "Chimie", days=8)
    d = ex.date  # aware UTC
    ics = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//\r\nBEGIN:VEVENT\r\nUID:q1\r\n"
           f"DTSTART:{d:%Y%m%dT%H%M%SZ}\r\nDTEND:{d:%Y%m%dT%H%M%SZ}\r\nSUMMARY:Examen Chimie\r\n"
           "DESCRIPTION:L'examen portera sur la cinétique et les équilibres.\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n").encode()
    imports.import_moodle(s, ics)
    assert sorted(t.name for t in ex.topics) == ["Cinétique", "Équilibres"]


# ---------------------------------------------------------------- verify + rate -> revision
def test_only_ready_topics_get_revision_and_table_keeps_proposals(s):
    ex = _exam(s)
    catalog.set_topics(s, ex.id, [("Mécanique", 3)])  # typed by hand: ready at once
    topics.propose(s, ex.id, ["Ondes"], "email")
    s.flush()
    planning.sync_revision_tasks(s, today(), now())
    titles = [t.title for t in s.scalars(select(Task).where(Task.exam_id == ex.id))]
    assert any("Mécanique" in x for x in titles) and not any("Ondes" in x for x in titles)
    catalog.set_topics(s, ex.id, [("Mécanique", 4)])  # saving the Exams table again...
    assert {t.name: t.status for t in ex.topics} == {"Mécanique": "kept", "Ondes": "proposed"}  # ...keeps the proposal


def test_exam_without_topics_waits_without_crashing(s, capsys, db_path):
    _exam(s)
    s.commit()
    planning.sync_revision_tasks(s, today(), now())
    cli.main(["--db", str(db_path), "exams"])
    out = json.loads(capsys.readouterr().out)
    assert out["exams"][0]["waiting_for_topics"] is True


def test_morning_brief_counts_waiting_topics(s):
    from planner.jobs import messages

    ex = _exam(s)
    topics.propose(s, ex.id, ["Ondes", "Optique"], "email")
    assert any("2 exam topic(s) waiting" in ln for ln in messages.morning_content(s, now()))


def test_checkin_confidence_updates_the_topic(s, capsys, db_path):
    ex = _exam(s, days=4)
    catalog.set_topics(s, ex.id, [("Ondes", 2)])
    planning.sync_revision_tasks(s, today(), now())
    task = s.scalars(select(Task).where(Task.exam_id == ex.id, Task.topic_id.is_not(None))).first()
    from planner.models import Block

    b = Block(task_id=task.id, start=now() - timedelta(hours=2), end=now() - timedelta(hours=1), state="approved",
              kind="revision", title=task.title)
    s.add(b)
    s.commit()
    assert cli.main(["--db", str(db_path), "mark-block", str(b.id), "done", "--confidence", "4"]) == 0
    capsys.readouterr()
    s.expire_all()
    assert s.get(Topic, task.topic_id).confidence == 4


# ---------------------------------------------------------------- CLI + web
def test_cli_exam_emails_and_propose_topics(s, capsys, db_path):
    ex = _exam(s)
    emails.process(s, [_mail("Physique : DS", "Bonjour, le DS approche.\nAu programme :\n- Optique\n" + "Privé. " * 80)])
    s.commit()
    cli.main(["--db", str(db_path), "exam-emails"])
    out = json.loads(capsys.readouterr().out)["emails"][0]
    assert out["matched_exam_id"] == ex.id and "Optique" in out["extract"] and "Privé" not in out["extract"]
    assert cli.main(["--db", str(db_path), "propose-topics", str(ex.id), "Optique", "Lentilles"]) == 0
    assert [t["name"] for t in json.loads(capsys.readouterr().out)["proposed"]] == ["Lentilles"]  # Optique already there


def test_web_verify_keep_rename_rate_and_reject(db_path, monkeypatch):
    monkeypatch.setattr(config, "current_mode", lambda: "demo")
    with session_scope(db_path) as s:
        demo.load_demo(s)
        settings.set_kv(s, "demo_loaded", True)
        ex = s.scalars(select(Exam).where(Exam.title.like("DS Math%"))).one()
        proposed = [t.id for t in ex.topics if t.status == "proposed"]
    assert len(proposed) == 2  # demo email: "Équations différentielles", "Développements limités" (Intégrales exists)
    from planner.web.app import create_app

    c = TestClient(create_app(), base_url="http://localhost", client=("127.0.0.1", 5000))
    page = c.get("/exams").text
    assert "2 topic(s) to verify" in page
    c.post(f"/exams/topic/{proposed[0]}", data={"action": "keep", "name": "Équa diff", "confidence": "2"})
    c.post(f"/exams/topic/{proposed[1]}", data={"action": "reject"})
    with session_scope(db_path) as s:
        a, b = s.get(Topic, proposed[0]), s.get(Topic, proposed[1])
        assert (a.name, a.ready, a.confidence) == ("Équa diff", True, 2) and b.status == "rejected"
