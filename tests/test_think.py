"""Step 4: thinking runs (twice a day + Sunday) started by tick, a fake `claude` only."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta

import pytest

from planner import settings
from planner.db import session_scope
from planner.models import ChatMessage, MemoryFact, SecretaryAction, ThinkRun
from planner.terminal import think, tools
from planner.timeutil import local_dt, now

TUE = date(2026, 12, 8)
SUN = date(2026, 12, 13)
TIMES = ["07:15", "19:00"]
WEEKLY = "Sun 18:30"


def at(d: date, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return local_dt(d, time(h, m))


# ---------------------------------------------------------------- when
@pytest.mark.parametrize("d, hhmm, done, expected", [
    (TUE, "07:00", set(), None),
    (TUE, "07:20", set(), "morning"),
    (TUE, "07:20", {"morning"}, None),
    (TUE, "12:00", {"morning"}, None),
    (TUE, "19:05", {"morning"}, "evening"),
    (SUN, "18:35", {"morning"}, "weekly"),
    (SUN, "19:30", {"morning", "weekly"}, None),  # Sunday: the weekly run replaces the evening one
])
def test_due_slots(d, hhmm, done, expected):
    assert think.due(at(d, hhmm), TIMES, WEEKLY, None, done) == expected


def test_wake_after_two_missed_slots_runs_once():
    n = at(TUE, "21:00")
    assert think.due(n, TIMES, WEEKLY, None, set()) == "evening"
    # the evening run happened: the missed morning never runs later that day
    assert think.due(at(TUE, "23:30"), TIMES, WEEKLY, n, {"evening"}) is None


def test_skip_when_last_run_under_2h():
    assert think.due(at(TUE, "19:05"), TIMES, WEEKLY, at(TUE, "17:30"), {"morning"}) is None
    assert think.due(at(TUE, "19:05"), TIMES, WEEKLY, at(TUE, "16:30"), {"morning"}) == "evening"


def test_lock_one_at_a_time_and_stale_lock(session):
    n = at(TUE, "19:05")
    assert think.acquire_lock(session, n)
    assert not think.acquire_lock(session, n + timedelta(minutes=5))
    assert think.acquire_lock(session, n + timedelta(minutes=15))  # stale after 2 × 360 s + 2 min
    think.release_lock(session)
    assert think.acquire_lock(session, n)


def test_maybe_think_off_switch(session):
    settings.set_(session, "think_enabled", False)
    assert think.maybe_think(session, at(TUE, "19:05")) is None
    settings.set_(session, "think_enabled", True)
    assert think.maybe_think(session, at(TUE, "19:05")) == "evening"
    assert think.maybe_think(session, at(TUE, "19:10")) is None  # locked


# ---------------------------------------------------------------- argv
def test_argv_has_no_bypass_and_only_atlas_tools(tmp_path, monkeypatch):
    fake = tmp_path / "claude"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setenv("CLAUDE_BIN", str(fake))
    for kind in ("think", "chat"):
        argv = tools.base_argv(kind, "sonnet")
        joined = " ".join(argv)
        assert "dangerously" not in joined and "bypassPermissions" not in joined
        assert argv[argv.index("--model") + 1] == "sonnet" and argv[argv.index("--tools") + 1] == "Bash"
        assert "--strict-mcp-config" in argv
        allowed = tools.allowed(kind)
        assert allowed and all(a.startswith(("Bash(atlas ", "Bash(bin/atlas ")) for a in allowed)
        assert "Bash(atlas mail show:*)" in allowed and "Bash(atlas week propose:*)" in allowed
        assert not any("tasks delete" in a or "settings set" in a for a in allowed)
    assert tools.base_argv("none", "sonnet")[tools.base_argv("none", "sonnet").index("--tools") + 1] == ""


# ---------------------------------------------------------------- answers
def test_parse_answer_tolerates_fences_and_rejects_bad_types():
    good = {"summary": ["a", "b", "c"], "questions": [], "memory": [], "week_diff": []}
    assert think.parse_answer("Here you go:\n```json\n" + json.dumps(good) + "\n```\nBye")["summary"] == ["a", "b", "c"]
    assert think.parse_answer(json.dumps(good))["questions"] == []
    with pytest.raises(ValueError):
        think.parse_answer(json.dumps({**good, "summary": "one string"}))
    with pytest.raises(ValueError):
        think.parse_answer(json.dumps({**good, "questions": ["1", "2", "3", "4"]}))
    with pytest.raises(ValueError):
        think.parse_answer(json.dumps({**good, "memory": [{"op": "delete", "text": "x"}]}))
    with pytest.raises(ValueError):
        think.parse_answer("no json here")
    long = think.parse_answer(json.dumps({**good, "summary": [str(i) for i in range(9)]}))
    assert len(long["summary"]) == 6  # extra lines are cut, not refused


def _fake(tmp_path, monkeypatch, script: str):
    fake = tmp_path / "claude"
    fake.write_text("#!/bin/sh\n" + script + "\n")
    fake.chmod(0o755)
    monkeypatch.setenv("CLAUDE_BIN", str(fake))
    return fake


def _result(text: str, session: str = "sess-1") -> str:
    out = {"type": "result", "subtype": "success", "is_error": False, "result": text, "session_id": session,
           "total_cost_usd": 0.01, "usage": {"input_tokens": 1200, "output_tokens": 300}, "num_turns": 4}
    return "cat > /dev/null; cat <<'EOF'\n" + json.dumps(out) + "\nEOF"


ANSWER = {"summary": ["DM Physique due Fri: 2 blocks left.", "INSA: DS moved to Mon.", "Gym target 2/3."],
          "questions": ["Keep Thursday evening free?"],
          "memory": [{"op": "add", "text": "Skips gym on Thursdays after TP", "topic": "gym"}], "week_diff": []}


def test_run_with_fake_claude_ok(db_path, tmp_path, monkeypatch):
    _fake(tmp_path, monkeypatch, _result(json.dumps(ANSWER)))
    rid = think.execute("evening", target=str(db_path), now_dt=at(TUE, "19:05"))
    with session_scope(db_path) as s:
        r = s.get(ThinkRun, rid)
        assert r.status == "ok" and r.ok and r.answer["summary"][0].startswith("DM Physique")
        assert r.model == "sonnet" and r.cost_usd == 0.01 and r.usage["input_tokens"] == 1200 and r.prompt_chars > 100
        f = s.query(MemoryFact).filter_by(text="Skips gym on Thursdays after TP").one()
        assert f.source == "planning run" and f.run_id == rid and f.status == "kept"
        assert settings.get_kv(s, "think_last_at") and not settings.get_kv(s, "think_lock")


def test_prompt_goes_by_stdin_with_origin(db_path, tmp_path, monkeypatch):
    log = tmp_path / "seen.txt"
    _fake(tmp_path, monkeypatch, f'echo "$ATLAS_ORIGIN" > {log}; for a in "$@"; do echo "[$a]" >> {log}; done; '
                                 + _result(json.dumps(ANSWER)))
    rid = think.execute("morning", target=str(db_path), now_dt=at(TUE, "07:20"))
    seen = log.read_text()
    assert seen.startswith(f"think:{rid}") and "[--output-format]" in seen and "[json]" in seen
    assert "Run `atlas feed`" not in seen and "What you know about the user" not in seen  # prompt on stdin, not in argv


def test_bad_json_retries_once_then_keeps_raw(db_path, tmp_path, monkeypatch):
    count = tmp_path / "n"
    _fake(tmp_path, monkeypatch, f'echo x >> {count}; ' + _result("Sorry, here is my thinking without JSON"))
    rid = think.execute("evening", target=str(db_path), now_dt=at(TUE, "19:05"))
    assert len(count.read_text().split()) == 2  # one retry
    with session_scope(db_path) as s:
        r = s.get(ThinkRun, rid)
        assert r.status == "bad_answer" and "without JSON" in r.raw


def test_retry_resumes_the_session(db_path, tmp_path, monkeypatch):
    log, count = tmp_path / "args", tmp_path / "n"
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    for f, text in ((good, json.dumps(ANSWER)), (bad, "nope")):
        f.write_text(json.dumps({"type": "result", "is_error": False, "result": text, "session_id": "sess-1",
                                 "total_cost_usd": 0.01, "usage": {"input_tokens": 10}}))
    script = (f'cat > /dev/null; echo x >> {count}; for a in "$@"; do echo "[$a]" >> {log}; done; '
              f'if [ "$(wc -l < {count})" -ge 2 ]; then cat {good}; else cat {bad}; fi')
    _fake(tmp_path, monkeypatch, script)
    rid = think.execute("evening", target=str(db_path), now_dt=at(TUE, "19:05"))
    assert "[--resume]" in log.read_text() and "[sess-1]" in log.read_text()
    with session_scope(db_path) as s:
        assert s.get(ThinkRun, rid).status == "ok"


def test_limited_run_card_says_so(db_path, tmp_path, monkeypatch):
    _fake(tmp_path, monkeypatch, "cat > /dev/null; echo 'Claude AI usage limit reached|1765000000' >&2; exit 1")
    rid = think.execute("evening", target=str(db_path), now_dt=at(TUE, "19:05"))
    with session_scope(db_path) as s:
        r = s.get(ThinkRun, rid)
        assert r.status == "limited" and not r.ok
        assert not settings.get_kv(s, "think_lock")
    card = think.card(rid, target=str(db_path))
    assert "usage limit" in card["status_line"].lower()


def test_missing_claude_fails_cleanly(db_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_BIN", "/nonexistent/claude")
    rid = think.execute("evening", target=str(db_path), now_dt=at(TUE, "19:05"))
    with session_scope(db_path) as s:
        assert s.get(ThinkRun, rid).status == "failed"


def test_desk_card_lists_undo_and_proposals_by_origin(db_path, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from planner.web.app import create_app

    _fake(tmp_path, monkeypatch, _result(json.dumps(ANSWER)))
    rid = think.execute("evening", target=str(db_path), now_dt=at(TUE, "19:05"))
    with session_scope(db_path) as s:
        s.add(SecretaryAction(kind="add_task", title="Added task “Acheter cahier”", status="done",
                              dedupe_key="a1", origin=f"think:{rid}", payload={}))
        s.add(SecretaryAction(kind="move_block", title="Move “DM” to Thu 18:00?", status="proposed",
                              dedupe_key="a2", origin=f"think:{rid}", payload={}))
        s.add(SecretaryAction(kind="add_task", title="Someone else's", status="done", dedupe_key="a3",
                              origin="chat:x", payload={}))
    c = TestClient(create_app(), base_url="http://localhost", client=("127.0.0.1", 5000))
    page = c.get("/").text
    assert "What Atlas thinks" in page and "DM Physique due Fri" in page and "Keep Thursday evening free?" in page
    assert "Acheter cahier" in page and "Move “DM” to Thu 18:00?" in page and "Someone else" not in page.split("What Atlas thinks")[1].split("</section>")[0]
    assert "Skips gym on Thursdays after TP" in page and "Run now" in page


def test_run_now_route_starts_in_background(db_path, monkeypatch):
    from fastapi.testclient import TestClient

    from planner.web.app import create_app

    started = []
    monkeypatch.setattr(think, "spawn", lambda kind: started.append(kind))
    c = TestClient(create_app(), base_url="http://localhost", client=("127.0.0.1", 5000))
    c.post("/think/run")
    assert started == ["manual"]
    c.post("/think/run")
    assert started == ["manual"]  # locked: one at a time


def test_settings_tab_saves_and_lists_runs(db_path, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from planner.web.app import create_app

    _fake(tmp_path, monkeypatch, _result(json.dumps(ANSWER)))
    think.execute("evening", target=str(db_path), now_dt=at(TUE, "19:05"))
    c = TestClient(create_app(), base_url="http://localhost", client=("127.0.0.1", 5000))
    page = c.get("/settings?tab=claude").text
    assert "Thinking runs" in page and "1200" in page  # the run's input tokens are listed
    c.post("/settings/claude", data={"think_enabled": "1", "think_times": "07:30, 20:00", "think_weekly": "Sun 18:00",
                                     "claude_model": "haiku", "think_timeout_s": "300"})
    c.post("/settings/claude", data={"think_times": "25:99", "think_weekly": "Funday", "claude_model": "rm -rf",
                                     "think_timeout_s": "5"})
    with session_scope(db_path) as s:
        assert settings.get(s, "think_enabled") is False
        assert settings.get(s, "think_times") == ["07:30", "20:00"] and settings.get(s, "think_weekly") == "Sun 18:00"
        assert settings.get(s, "claude_model") == "haiku" and settings.get(s, "think_timeout_s") == 60


# ---------------------------------------------------------------- the user's answers to "Asks you"
def _asked(db_path, *questions, started):
    with session_scope(db_path) as s:
        s.add(ThinkRun(kind="evening", started_at=started, model="sonnet", status="ok", ok=True,
                       answer={"summary": ["x"], "questions": list(questions)}))


def _client():
    from fastapi.testclient import TestClient

    from planner.web.app import create_app

    return TestClient(create_app(), base_url="http://localhost", client=("127.0.0.1", 5000))


def _answers(db_path):
    with session_scope(db_path) as s:
        return {q["text"]: q["answer"] for q in think.latest_card(s)["questions"]}


def test_answers_are_sent_together_in_one_form(db_path):
    _asked(db_path, "Free Thursday?", "Gym on Friday?", started=now() - timedelta(hours=1))
    c = _client()
    card = c.get("/").text.split("What Atlas thinks")[1].split("</section>")[0]
    assert card.count("data-chat-answer") == 1 and card.count('name="answer"') == 2 and "Send answers" in card
    assert 'aria-live="polite"' in card
    # htmx must not post the form as well: the page swap would drop the answer being streamed
    assert 'hx-boost="false"' in card.split("data-chat-answer")[0].rsplit("<form", 1)[1]
    c.post("/think/answer", data={"question": ["Free Thursday?", "Gym on Friday?"], "answer": ["Yes, keep it", " "]})
    with session_scope(db_path) as s:
        assert [m.text for m in s.query(ChatMessage)] == ["Atlas asked: Free Thursday?\nMy answer: Yes, keep it"]
    assert _answers(db_path) == {"Free Thursday?": "Yes, keep it", "Gym on Friday?": ""}
    page = c.get("/").text
    assert "Yes, keep it" in page and page.count("data-answered") == 1
    c.post("/think/answer", data={"question": ["Free Thursday?", "Gym on Friday?"], "answer": ["No, sorry", "18:00"]})
    with session_scope(db_path) as s:
        assert s.query(ChatMessage).count() == 2  # one message for both answers
    assert _answers(db_path) == {"Free Thursday?": "No, sorry", "Gym on Friday?": "18:00"}  # the latest answer counts


def test_single_answer_still_works_and_empty_saves_nothing(db_path):
    c = _client()
    c.post("/think/answer", data={"question": "Free Thursday?", "answer": "yes"})
    c.post("/think/answer", data={"question": ["a", "b"], "answer": ["", " "]})
    with session_scope(db_path) as s:
        assert [m.text for m in s.query(ChatMessage)] == ["Atlas asked: Free Thursday?\nMy answer: yes"]


def test_answered_only_by_exact_question_since_the_run(db_path):
    start = now() - timedelta(hours=1)
    _asked(db_path, "Free Thursday?", "Gym?", "Two\n lines?", started=start)
    with session_scope(db_path) as s:
        s.add(ChatMessage(role="me", text="Atlas asked: Gym?\nMy answer: old", created_at=start - timedelta(hours=1)))
        s.add(ChatMessage(role="me", text="Atlas asked: Free Thursday? Really?\nMy answer: other"))
        s.add(ChatMessage(role="me", text="I think: Atlas asked: Gym?\nMy answer: quoted"))
        s.add(ChatMessage(role="claude", text="Atlas asked: Gym?\nMy answer: not the user"))
        s.add(ChatMessage(role="me", text="Atlas asked: Two lines?\nMy answer: ok"))
    assert _answers(db_path) == {"Free Thursday?": "", "Gym?": "", "Two lines?": "ok"}


def test_long_batch_reaches_the_card_and_the_feed_whole(db_path):
    from planner.services import feed

    qs, long = ["Q1" * 150, "Q2" * 150, "Q3" * 150], "a" * 1999 + "z"
    _asked(db_path, *qs, started=now() - timedelta(hours=1))
    _client().post("/think/answer", data={"question": qs, "answer": [long] * 3})
    assert _answers(db_path) == dict.fromkeys(qs, long)
    with session_scope(db_path) as s:
        out = feed.build(s, now() - timedelta(hours=1), now())
        assert out["chat"][0]["text"].count(long) == 3
