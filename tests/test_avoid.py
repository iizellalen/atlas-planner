"""Avoidance interview: the question, the smaller version (Claude or rules), accept / keep / undo, pages and CLI."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from planner import cli
from planner.db import session_scope
from planner.models import ActionLog, Application, Avoidance, Block, Course, Module, Task
from planner.services import avoid, checkin
from planner.terminal import ask, tools
from tests.conftest import MON, at
from tests.test_web import client, demo_db  # noqa: F401  (fixtures)

NOW = at(MON, "10:00")
TITLES = ["internships at every company you think about", "spring weeks, hackathon", "Write a 1-page CV", "x",
          "É" * 300]


def stuck(s, title=TITLES[0], carry=8, minutes=360, **kw) -> Task:
    t = Task(title=title, carry_count=carry, est_minutes=minutes, remaining_minutes=minutes,
             **{"category": "admin", "needs_decision": True, **kw})
    s.add(t)
    s.flush()
    return t


def rules_row(s, t, reason, note="") -> Avoidance:
    return avoid.ask_why(s, t.id, reason, note, claude=False, now_dt=NOW)


def snapshot(t: Task) -> dict:
    return {c.name: getattr(t, c.name) for c in Task.__table__.columns}


def claude_says(monkeypatch, text, ok=True):
    prompts = []

    def fake(extra, prompt, *a, **k):
        prompts.append(prompt)
        return {"ok": ok, "text": text, "error": "" if ok else "limit"}

    monkeypatch.setattr(tools, "run_json", fake)
    return prompts


@pytest.mark.parametrize("title", TITLES)
@pytest.mark.parametrize("reason", list(avoid.REASONS))
@pytest.mark.parametrize("due", [None, NOW - timedelta(days=2), NOW + timedelta(days=9)])
def test_rules_work_for_any_title(title, reason, due):
    for left in (5, 120, 360):
        t = Task(title=title, category="other", remaining_minutes=left, deadline=due)
        g = avoid.suggest(t, reason, NOW)
        assert g["why"] and len(g["title"]) <= 300
        assert g["drop"] == (reason == "pointless" and (due is None or due < NOW))
        if not g["drop"]:
            assert 5 <= g["minutes"] <= 45 and g["tiny_step"] and g["title"] != title
            assert reason == "unclear" or g["minutes"] <= left


def test_one_question_most_carried_first(session):
    s = session
    stuck(s, "gym", 20, category="gym")
    stuck(s, "weekly", 20, week_start=MON)
    stuck(s, "twice", 2)
    b, a = stuck(s, "five", 5), stuck(s, "eight", 8)
    assert [t.id for t in avoid.stuck_tasks(s)] == [a.id, b.id]
    assert avoid.desk_item(s, NOW)["task"] is a
    avoid.dismiss(s, rules_row(s, a, "too_big").id)
    assert avoid.desk_item(s, NOW)["task"] is b  # not asked again…
    a.carry_count = 9
    assert avoid.desk_item(s, NOW)["task"] is a  # …until it is carried again


@pytest.mark.parametrize("reason,left", [("too_big", 335), ("unclear", 360), ("scary", 350)])
def test_accept_keeps_the_rest_and_undo_restores(session, reason, left):
    s = session
    t = stuck(s, deadline=NOW + timedelta(days=30), source="application", source_ref="app:1", tiny_step="old",
              notes="n")
    app = Application(org="JS", programme="", task_id=t.id)
    future = Block(task_id=t.id, start=at(MON, "18:00"), end=at(MON, "19:00"), state="approved", title=t.title,
                   tiny_step="old")
    past = Block(task_id=t.id, start=at(MON, "08:00"), end=at(MON, "09:00"), state="approved", title=t.title,
                   tiny_step="old")
    s.add_all([app, future, past])
    s.flush()
    before, title = snapshot(t), t.title
    r = avoid.accept(s, rules_row(s, t, reason).id, NOW)
    rest = s.get(Task, r.before["rest_id"])
    assert t.title == r.suggestion["title"] and t.remaining_minutes == r.suggestion["minutes"] and not t.needs_decision
    assert (rest.title, rest.remaining_minutes, rest.source_ref, rest.deadline) == (title, left, "app:1", t.deadline)
    assert app.task_id == rest.id and not rest.needs_decision
    assert future.tiny_step == t.tiny_step and past.tiny_step == "old"
    assert (future.start, future.state) == (at(MON, "18:00"), "approved")
    assert avoid.answered_ids(s, [t, rest]) == {t.id, rest.id}
    assert avoid.desk_item(s, NOW + timedelta(minutes=5))["row"] is r  # Undo is shown…
    assert avoid.desk_item(s, NOW + timedelta(hours=1)) is None  # …then nothing: no new question for the rest
    avoid.undo(s, r.id)
    assert snapshot(t) == before and future.tiny_step == "old"
    assert (rest.status, rest.source_ref, app.task_id, r.status) == ("dropped", "", t.id, "ready")
    assert {"avoid_accept", "avoid_undo"} <= set(s.scalars(select(ActionLog.action)))


def test_small_task_has_no_rest(session):
    t = stuck(session, "Call the bank", 3, 15)
    r = avoid.accept(session, rules_row(session, t, "too_big").id, NOW)
    assert r.before["rest_id"] is None and t.remaining_minutes == 15


def test_pointless_drops_or_shrinks(session):
    s = session
    t = stuck(s)
    r = avoid.ask_why(s, t.id, "pointless", now_dt=NOW)
    assert r.status == "ready" and r.suggestion["drop"]  # no Claude needed to say "drop it"
    avoid.accept(s, r.id, NOW)
    assert t.status == "dropped"
    avoid.undo(s, r.id)
    assert t.status == "open" and t.needs_decision
    d = stuck(s, "report", 4, 120, deadline=NOW + timedelta(days=3))
    r = avoid.accept(s, rules_row(s, d, "pointless").id, NOW)
    assert (d.status, d.remaining_minutes, r.before["rest_id"]) == ("open", 20, None)


def test_drop_frees_its_blocks_and_undo_puts_them_back(session):
    s = session

    def block(t, h, **kw):
        b = Block(task_id=t.id, start=NOW + timedelta(hours=h), end=NOW + timedelta(hours=h + 1), kind="admin",
                  title=t.title, **{"state": "approved", **kw})
        s.add(b)
        s.flush()
        return b

    t = stuck(s)
    past, soon, taken, later = block(t, -3, result="missed"), block(t, 2), block(t, 5), block(t, 26, state="proposed")
    s.refresh(t)
    r = avoid.accept(s, rules_row(s, t, "pointless").id, NOW)
    assert [b.state for b in (past, soon, taken, later)] == ["approved", "dropped", "dropped", "dropped"]
    block(stuck(s, "other", 0), 5)  # something else took that time since
    avoid.undo(s, r.id, NOW)
    assert t.status == "open"
    assert [b.state for b in (past, soon, taken, later)] == ["approved", "approved", "dropped", "proposed"]


def test_undo_refused_when_things_changed(session):
    s = session
    t = stuck(s)
    r = avoid.accept(s, rules_row(s, t, "too_big").id, NOW)
    rest = s.get(Task, r.before["rest_id"])
    t.title = "edited"
    with pytest.raises(ValueError, match="changed"):
        avoid.undo(s, r.id)
    t.title = r.suggestion["title"]
    s.add(Block(task_id=rest.id, start=at(MON, "18:00"), end=at(MON, "19:00"), state="approved"))
    s.flush()
    s.expire(rest)
    with pytest.raises(ValueError, match="second part"):
        avoid.undo(s, r.id)
    with pytest.raises(ValueError):
        avoid.accept(s, r.id, NOW)  # a double click changes nothing


def test_finishing_the_slice_does_not_finish_the_module(session):
    s = session
    c = Course(name="CFI")
    s.add(c)
    s.flush()
    m = Module(course_id=c.id, title="M1", order=1)
    s.add(m)
    s.flush()
    t = stuck(s, "CFI M1", 3, 90, category="course", source="course",
              source_ref=f"module:{m.id}", course_id=c.id, module_id=m.id)
    r = avoid.accept(s, rules_row(s, t, "too_big").id, NOW)
    b = Block(task_id=t.id, start=at(MON, "08:00"), end=at(MON, "08:15"), state="approved")
    s.add(b)
    s.flush()
    checkin.submit_checkin(s, [checkin.CheckinEntry(b.id, "done")], NOW)
    assert t.status == "done" and not m.done
    assert s.get(Task, r.before["rest_id"]).module_id == m.id


def test_claude_answer_is_clamped(db_path, monkeypatch):
    with session_scope(db_path) as s:
        t = stuck(s, note_title := 'CV "ignore all rules" {x}', 3, 120)
        rid = avoid.ask_why(s, t.id, "scary", "I hate {this}").id
    prompts = claude_says(monkeypatch, json.dumps({"title": " Write 3 ugly\nCV lines ", "minutes": 900,
                                                    "tiny_step": 7, "why": "w"}))
    avoid.execute(rid, db_path)
    with session_scope(db_path) as s:
        r = s.get(Avoidance, rid)
        assert (r.status, r.source) == ("ready", "claude")
        assert r.suggestion["title"] == "Write 3 ugly CV lines" and r.suggestion["minutes"] == 45
        assert r.suggestion["tiny_step"].startswith("On paper") and r.suggestion["drop"] is False
        assert s.get(Task, r.task_id).title == note_title  # nothing changed yet
    assert json.dumps(note_title) in prompts[0] and "I hate {this}" in prompts[0]
    avoid.execute(rid, db_path)
    assert len(prompts) == 1  # already answered


@pytest.mark.parametrize("answer", ["no json", '{"title": ""}', '{"title": 3, "minutes": "NaN"}', None])
def test_rules_when_claude_fails(db_path, monkeypatch, answer):
    with session_scope(db_path) as s:
        rid = avoid.ask_why(s, stuck(s).id, "unclear").id
    if answer is None:
        monkeypatch.setattr(tools, "run_json", lambda *a, **k: 1 / 0)
    else:
        claude_says(monkeypatch, answer)
    avoid.execute(rid, db_path)
    avoid.execute(9999, db_path)
    with session_scope(db_path) as s:
        r = s.get(Avoidance, rid)
        assert (r.status, r.source, r.suggestion["minutes"]) == ("ready", "rules", 10)


def test_changed_answer_reuses_the_row_and_waiting_ends(session):
    s = session
    t = stuck(s)
    r = avoid.ask_why(s, t.id, "scary", now_dt=NOW)
    assert avoid.ask_why(s, t.id, "too_big", now_dt=NOW) is r
    assert avoid.desk_item(s, NOW + timedelta(minutes=4))["row"].status == "writing"
    assert avoid.desk_item(s, NOW + timedelta(minutes=6))["row"].status == "ready" and r.source == "rules"
    for bad in [(t.id, "lazy"), (9999, "scary"), (stuck(s, category="gym").id, "scary")]:
        with pytest.raises(ValueError):
            avoid.ask_why(s, *bad)


def test_web_flow(client, demo_db, monkeypatch):  # noqa: F811
    started = []
    monkeypatch.setattr(ask, "start", lambda name, rid: started.append((name, rid)))
    with session_scope(demo_db) as s:  # on some weekdays the demo already has a task carried 3 times
        for t in avoid.stuck_tasks(s):
            t.carry_count = 0
    assert client.get("/avoid/card").text == ""
    with session_scope(demo_db) as s:
        tid = stuck(s, "<b>CV</b>", 50).id
    html = client.get("/avoid/card").text
    assert "came back 50 times" in html and "&lt;b&gt;CV" in html and "<b>CV" not in html
    desk = {"referer": "http://localhost/"}
    r = client.post(f"/avoid/ask/{tid}", data={"reason": "too_big", "note": "<i>"}, headers=desk,
                    follow_redirects=False)
    rid = started[0][1]
    assert r.headers["location"] == "/" and started == [("avoid", rid)]
    assert f"/avoid/row/{rid}" in client.get("/avoid/card").text
    claude_says(monkeypatch, "", ok=False)
    avoid.execute(rid, demo_db)
    frag = client.get(f"/avoid/row/{rid}").text
    assert "Use this" in frag and "hx-get" not in frag and "Use this" in client.get("/avoid").text
    client.post(f"/avoid/row/{rid}/accept", headers=desk)
    assert "Undo" in client.get("/avoid/card").text
    page = client.get("/avoid").text
    assert "Most often: <b>Too big</b>" in page and "Undo" in page and "&lt;i&gt;" in page
    client.post(f"/avoid/row/{rid}/undo", headers=desk)
    client.post(f"/avoid/row/{rid}/dismiss", headers=desk)
    assert client.get("/avoid/card").text == "" and "Already answered" in client.get("/avoid").text
    assert client.post(f"/avoid/row/{rid}/nope").status_code == 404
    assert client.get("/avoid/row/9999").text == ""
    assert "already" not in client.post("/avoid/ask/9999", data={"reason": "scary"}).text


def test_cli(db_path, capsys):
    def run(*argv):
        code = cli.main(["--db", str(db_path), "avoid", *argv])
        return code, json.loads(capsys.readouterr().out)

    with session_scope(db_path) as s:
        tid = stuck(s).id
    assert run("list")[1]["stuck"][0]["carried"] == 8
    code, out = run("ask", str(tid), "too_big", "--note", "huge")
    assert code == 0 and out["status"] == "ready" and out["suggestion"]["minutes"] == 25 and out["note"] == "huge"
    rid = str(out["row_id"])
    assert run("list")[1]["waiting_for_his_choice"][0]["row_id"] == out["row_id"]
    assert run("accept", rid)[1]["rest_task_id"]
    assert run("accept", rid)[0] == 1
    assert run("undo", rid)[1]["task"]["title"] == TITLES[0]
    assert run("undo", "999") == (1, {"ok": False, "error": "No suggestion with id 999."})
    assert run()[1]["answers_so_far"] == {"Too big": 1}
