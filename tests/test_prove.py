"""Prove-it blocks: question, answer, verdict, confidence, and Claude being down. No real claude."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from planner import cli, settings
from planner.db import session_scope
from planner.models import Block, Exam, Proof, Task, Topic
from planner.services import prove
from planner.terminal import ask, tools
from tests.conftest import MON, at
from tests.test_web import client, demo_db  # noqa: F401  (fixtures)

NOW = at(MON, "17:55")
Q = "Calculer la somme de la série ∑ 1/(n(n+1)) pour n ≥ 1."
SOL = "SECRET-SOLUTION : télescopage, somme = 1."


@pytest.fixture()
def calls(monkeypatch):
    """ask.start only records the row id: no process."""
    ids: list[int] = []
    monkeypatch.setattr(ask, "start", lambda name, row_id: ids.append(row_id))
    return ids


def claude(monkeypatch, answer=None):
    """Fake claude: answers with this dict (None = down). Returns the prompts it got."""
    prompts: list[str] = []

    def run(extra, prompt, *a, **k):
        prompts.append(prompt)
        return {"ok": answer is not None, "text": json.dumps(answer), "error": "" if answer else "limit"}

    monkeypatch.setattr(tools, "run_json", run)
    return prompts


def make_block(target, start=None, topic=True, confidence=2, **kw) -> int:
    start = start or at(MON, "18:00")
    with session_scope(target) as s:
        ex = Exam(title="IE Maths", subject="Maths", date=start + timedelta(days=20), status="confirmed")
        ex.topics = [Topic(name="Séries entières", confidence=confidence), Topic(name="Vieux sujet", status="rejected")]
        s.add(ex)
        s.flush()
        t = Task(title="Révision Maths", category="revision", exam_id=ex.id,
                 topic_id=ex.topics[0].id if topic else None)
        t.blocks = [Block(**{"start": start, "end": start + timedelta(hours=1), "state": "approved", "kind": "revision",
                             "title": t.title, **kw})]
        s.add(t)
        s.flush()
        return t.blocks[0].id


def new_question(target, bid, now_dt=NOW) -> int:
    with session_scope(target) as s:
        p, new = prove.request_question(s, bid, now_dt)
        assert new
        return p.id


def proof(target, pid) -> Proof:
    with session_scope(target) as s:
        return s.get(Proof, pid)


def test_question_then_check(db_path, monkeypatch):
    bid = make_block(db_path)
    pid = new_question(db_path, bid)
    prompts = claude(monkeypatch, {"question": Q, "solution": SOL})
    prove.execute(pid, db_path)
    p = proof(db_path, pid)
    assert (p.status, p.source, p.question) == ("ready", "claude", Q)
    assert prove.solution(p) is None
    assert "Séries entières" in prompts[0] and "question facile" in prompts[0] and "Vieux sujet" not in prompts[0]

    with session_scope(db_path) as s:
        assert prove.answer(s, pid, " 1 ", NOW)[1]
    prompts = claude(monkeypatch, {"verdict": "Solid", "feedback": "Bravo, c'est juste."})
    prove.execute(pid, db_path)
    p = proof(db_path, pid)
    assert (p.status, p.verdict, p.feedback) == ("answered", "solid", "Bravo, c'est juste.")
    assert prove.solution(p) == SOL and SOL in prompts[0]
    prove.execute(pid, db_path)  # a second run changes nothing and asks nothing
    assert len(prompts) == 1


def test_asking_presses_started_only_on_the_day(db_path):
    today_, tomorrow = make_block(db_path), make_block(db_path, at(MON + timedelta(days=1), "18:00"))
    proposed = make_block(db_path, state="proposed")
    for bid in (today_, tomorrow, proposed):
        new_question(db_path, bid)
    with session_scope(db_path) as s:
        assert s.get(Block, today_).started_at == NOW
        assert s.get(Block, tomorrow).started_at is None and s.get(Block, proposed).started_at is None


def test_no_second_question_before_the_first_is_answered(db_path):
    bid = make_block(db_path)
    pid = new_question(db_path, bid)
    with session_scope(db_path) as s:
        assert prove.request_question(s, bid, NOW)[1] is False
        prove.simple_question(s, pid)
        assert prove.request_question(s, bid, NOW)[1] is False
        prove.stuck(s, pid, now_dt=NOW)
    assert new_question(db_path, bid) != pid


def test_claude_down(db_path, monkeypatch):
    bid = make_block(db_path)
    claude(monkeypatch)
    seen = set()
    for _ in prove.RULES:
        pid = new_question(db_path, bid)
        prove.execute(pid, db_path)
        p = proof(db_path, pid)
        assert (p.status, p.source) == ("ready", "rules") and "Séries entières" in p.question
        seen.add(p.question)
        with session_scope(db_path) as s:
            # no solution to check against: no Claude call
            assert prove.answer(s, pid, "fait", NOW)[1] is False
            assert prove.state(s.get(Proof, pid), NOW) == "selfcheck"
            prove.self_check(s, pid, "partly", NOW)
    assert len(seen) == len(prove.RULES)
    pid = new_question(db_path, bid)  # all used: the oldest one again
    prove.execute(pid, db_path)
    assert proof(db_path, pid).question == prove.RULES[0].format(x="Séries entières")


@pytest.mark.parametrize("bad", [{"question": Q}, {"question": "?", "solution": "x"},
                                 {"question": [1], "solution": {}}])
def test_unusable_question(db_path, monkeypatch, bad):
    pid = new_question(db_path, make_block(db_path))
    claude(monkeypatch, bad)
    prove.execute(pid, db_path)
    assert proof(db_path, pid).source == "rules"


def test_same_question_twice_is_refused(db_path, monkeypatch):
    bid = make_block(db_path)
    prompts = claude(monkeypatch, {"question": Q, "solution": SOL})
    for source in ("claude", "rules"):
        pid = new_question(db_path, bid)
        prove.execute(pid, db_path)
        assert proof(db_path, pid).source == source
        with session_scope(db_path) as s:
            prove.stuck(s, pid, now_dt=NOW)
    assert Q not in prompts[0] and Q in prompts[1]


@pytest.mark.parametrize("answer", [None, {"verdict": "perfect", "feedback": "x"}])
def test_checking_falls_back_to_self_check(db_path, monkeypatch, answer):
    pid = new_question(db_path, make_block(db_path))
    claude(monkeypatch, {"question": Q, "solution": SOL})
    prove.execute(pid, db_path)
    with session_scope(db_path) as s:
        prove.answer(s, pid, "1", NOW)
    claude(monkeypatch, answer)
    prove.execute(pid, db_path)
    with session_scope(db_path) as s:
        p = s.get(Proof, pid)
        assert prove.state(p, NOW) == "selfcheck" and prove.solution(p, NOW) == SOL
        with pytest.raises(ValueError):
            prove.self_check(s, pid, "great", NOW)
        assert prove.self_check(s, pid, "solid", NOW).verdict == "solid"


def test_crash_never_escapes(db_path, monkeypatch):
    pid = new_question(db_path, make_block(db_path))

    def boom(*a, **k):
        raise RuntimeError("private text")

    monkeypatch.setattr(tools, "run_json", boom)
    prove.execute(pid, db_path)
    p = proof(db_path, pid)
    assert (p.status, p.source, p.error) == ("ready", "rules", "RuntimeError")
    prove.execute(9999, db_path)


def test_gives_up_after_five_minutes(db_path, monkeypatch):
    bid = make_block(db_path)
    pid = new_question(db_path, bid)
    later = NOW + timedelta(minutes=6)
    with session_scope(db_path) as s:
        assert prove.state(s.get(Proof, pid), later) == "late"
    assert new_question(db_path, bid, later) != pid
    prompts = claude(monkeypatch, {"question": Q, "solution": SOL})
    prove.execute(pid, db_path)  # the old job finally runs: ignored, no Claude call
    assert proof(db_path, pid).status == "failed" and not prompts


@pytest.mark.parametrize("before,verdict,after", [(2, "solid", 3), (5, "solid", None), (3, "partly", None),
                                                  (3, "stuck", 2), (1, "stuck", None)])
def test_confidence_only_changes_on_apply(db_path, before, verdict, after):
    pid = new_question(db_path, make_block(db_path, confidence=before))
    with session_scope(db_path) as s:
        prove.simple_question(s, pid)
        prove.answer(s, pid, "x", NOW)
        p = prove.self_check(s, pid, verdict, NOW)
        topic = s.get(Topic, p.topic_id)
        assert topic.confidence == before
        assert prove.suggestion(s, p) == ((before, after) if after else None)
        if after:
            prove.apply_confidence(s, pid)
            assert (topic.confidence, p.confidence_before, p.confidence_after) == (after, before, after)
        with pytest.raises(ValueError):  # one step per proof
            prove.apply_confidence(s, pid)
        assert topic.confidence == (after or before)


def test_his_own_rating_wins_and_no_topic_means_no_confidence(db_path):
    pid = new_question(db_path, make_block(db_path))
    other = new_question(db_path, make_block(db_path, topic=False))
    with session_scope(db_path) as s:
        for x in (pid, other):
            prove.simple_question(s, x)
            prove.stuck(s, x, now_dt=NOW)
        p = s.get(Proof, pid)
        s.get(Topic, p.topic_id).confidence = 4
        assert prove.suggestion(s, p) is None
        assert prove.suggestion(s, s.get(Proof, other)) is None
        assert "Maths" in s.get(Proof, other).question


def test_unrated_topic(db_path):
    pid = new_question(db_path, make_block(db_path))
    with session_scope(db_path) as s:
        p = s.get(Proof, pid)
        s.get(Topic, p.topic_id).rated = False
        prove.simple_question(s, pid)
        prove.stuck(s, pid, now_dt=NOW)
        assert p.confidence_before is None and prove.suggestion(s, p) == (None, 2)


def test_web_flow(client, demo_db, calls, monkeypatch):  # noqa: F811
    bid = make_block(demo_db)
    url = f"/prove/block/{bid}"
    page = client.get(f"/blocks/{bid}")
    assert f'hx-get="{url}"' in page.text
    assert "Give me one question" in client.get(url).text and not calls

    r = client.post(url, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/blocks/{bid}"
    client.post(url)  # double click
    assert len(calls) == 1
    pid = calls[0]
    assert "load delay:3s" in client.get(url).text

    claude(monkeypatch, {"question": Q + " <script>x</script>", "solution": SOL})
    prove.execute(pid, demo_db)
    for path in (url, "/prove"):
        text = client.get(path).text
        assert "&lt;script&gt;x" in text and "SECRET-SOLUTION" not in text and "load delay" not in text
    client.post(f"/prove/{pid}/answer", data={"do": "check", "answer": " "})
    assert proof(demo_db, pid).status == "ready"

    client.post(f"/prove/{pid}/answer", data={"do": "check", "answer": "somme = 1"})
    assert calls == [pid, pid]
    text = client.get(url).text
    assert "Checking" in text and "SECRET-SOLUTION" not in text
    claude(monkeypatch, {"verdict": "solid", "feedback": "Juste."})
    prove.execute(pid, demo_db)
    text = client.get(url).text
    assert "SECRET-SOLUTION" in text and "Juste." in text and "Confidence 2 → 3?" in text
    client.post(f"/prove/{pid}/confidence")
    assert "Confidence 2 → 3 ✓" in client.get(url).text
    assert "SECRET-SOLUTION" in client.get("/prove").text


def test_web_stuck_and_self_check(client, demo_db, calls):  # noqa: F811
    bid = make_block(demo_db)
    client.post(f"/prove/block/{bid}")
    client.post(f"/prove/{calls[0]}/simple")
    client.post(f"/prove/{calls[0]}/answer", data={"do": "stuck", "answer": ""})
    assert proof(demo_db, calls[0]).verdict == "stuck"
    client.post(f"/prove/block/{bid}")
    client.post(f"/prove/{calls[1]}/simple")
    client.post(f"/prove/{calls[1]}/answer", data={"do": "check", "answer": "fait"})
    assert "How was it?" in client.get(f"/prove/block/{bid}").text
    client.post(f"/prove/{calls[1]}/verdict", data={"verdict": "solid"})
    assert proof(demo_db, calls[1]).verdict == "solid" and len(calls) == 2


def test_web_empty_when_not_concerned(client, demo_db, calls):  # noqa: F811
    bid = make_block(demo_db)
    for path in ("/prove/block/999999", f"/prove/block/{make_block(demo_db, kind='gym')}",
                 f"/prove/block/{make_block(demo_db, state='removed')}"):
        r = client.get(path)
        assert r.status_code == 200 and r.text == ""
    with session_scope(demo_db) as s:
        settings.set_(s, "prove_enabled", False)
    assert client.get(f"/prove/block/{bid}").text == ""
    client.post(f"/prove/block/{bid}")
    client.post("/prove/999999/verdict", data={"verdict": "solid"})
    assert not calls


def test_job_that_cannot_start(client, demo_db, monkeypatch):  # noqa: F811
    def broken(*a):
        raise OSError("no process")

    monkeypatch.setattr(ask, "start", broken)
    bid = make_block(demo_db)
    client.post(f"/prove/block/{bid}")
    assert "Claude wasn't available" in client.get(f"/prove/block/{bid}").text


def test_clean():
    assert prove._clean("Résultat\u00a0: $x²$\x00\nfin", 100) == "Résultat : x²\nfin"
    assert prove._clean(None, 10) == ""


def test_cli(db_path, monkeypatch, capsys):
    pid = new_question(db_path, make_block(db_path))
    claude(monkeypatch, {"question": Q, "solution": SOL})
    prove.execute(pid, db_path)

    def run(*argv):
        code = cli.main(["--db", str(db_path), "prove", *argv])
        return code, json.loads(capsys.readouterr().out)

    code, out = run("show", str(pid))
    assert code == 0 and out["question"] == Q and out["solution"] is None and "SECRET" not in json.dumps(out)
    with session_scope(db_path) as s:
        exam_id = prove.stuck(s, pid, now_dt=NOW).exam_id
    assert run("show", str(pid))[1]["solution"] == SOL
    code, out = run("list", "--exam", str(exam_id))
    assert [(x["id"], x["verdict"], x["topic"]) for x in out["proofs"]] == [(pid, "stuck", "Séries entières")]
    assert run("list", "--exam", "999")[0] == 1 and run("show", "999")[0] == 1
