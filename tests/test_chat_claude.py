"""Step 6: the corner chat runs the real `claude` CLI (a fake one here): stream-json, resume,
small writes with Undo, proposals for approved blocks, the old rules as the fallback."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from planner import settings
from planner.db import session_scope
from planner.models import Block, ChatMessage, Task
from planner.terminal import chat
from planner.timeutil import now


def lines(*events) -> str:
    return "\n".join(json.dumps(e) for e in events)


INIT = {"type": "system", "subtype": "init", "session_id": "sess-42", "tools": ["Bash"]}


def say(text):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}, "session_id": "sess-42"}


def tool(cmd):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": cmd}}]}}


DONE = {"type": "result", "subtype": "success", "is_error": False, "result": "ok", "session_id": "sess-42"}


def fake(tmp_path, monkeypatch, body: str):
    f = tmp_path / "claude"
    f.write_text("#!/bin/sh\ncat > /dev/null\n" + body + "\n")
    f.chmod(0o755)
    monkeypatch.setenv("CLAUDE_BIN", str(f))
    return f


def emit(tmp_path, name, *events) -> str:
    p = tmp_path / name
    p.write_text(lines(*events) + "\n")
    return f"cat {p}"


@pytest.fixture()
def c(db_path):
    from planner.web.app import create_app

    return TestClient(create_app(), base_url="http://localhost", client=("127.0.0.1", 5000))


def stream(c, message, **kw):
    r = c.post("/api/claude/chat", json={"message": message, **kw})
    return r.status_code, [json.loads(x) for x in r.text.splitlines() if x.strip()]


def test_parse_stream_events():
    raw = [json.dumps(INIT), "not json", json.dumps(say("Je regarde.")), json.dumps(tool("atlas tasks list")),
           json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "{...}"}]}}),
           json.dumps(tool("cat .env")), json.dumps(say("C'est fait.")), json.dumps(DONE)]
    ev = list(chat.parse_stream(raw))
    assert ev[0] == {"type": "session", "id": "sess-42"}
    assert [e["text"] for e in ev if e["type"] == "text"] == ["Je regarde.", "C'est fait."]
    assert [e["command"] for e in ev if e["type"] == "tool"] == ["atlas tasks list"]  # only atlas lines are shown
    assert ev[-1] == {"type": "done"}
    err = list(chat.parse_stream([json.dumps({"type": "result", "is_error": True, "result": "Claude AI usage limit reached"})]))
    assert err == [{"type": "error", "text": "Claude AI usage limit reached", "limited": True}]


def test_chat_adds_task_with_undo(c, db_path, tmp_path, monkeypatch):
    run_atlas = '"$ATLAS_ROOT/bin/atlas" tasks add "Rendre dossier CAF" --due 2026-12-12 --minutes 30 > /dev/null'
    fake(tmp_path, monkeypatch, emit(tmp_path, "a", INIT, tool("atlas tasks add ...")) + "\n" + run_atlas + "\n"
         + emit(tmp_path, "b", say("Ajouté : Rendre dossier CAF, pour le 12/12."), DONE))
    code, ev = stream(c, "ajoute un rappel pour la deadline du 12 déc (dossier CAF)")
    assert code == 200
    assert "Ajouté" in "".join(e.get("text", "") for e in ev if e["type"] == "text")
    acts = [e for e in ev if e["type"] == "actions"][0]["items"]
    assert len(acts) == 1 and acts[0]["status"] == "done" and "Rendre dossier CAF" in acts[0]["title"]
    with session_scope(db_path) as s:
        t = s.query(Task).filter_by(title="Rendre dossier CAF").one()
        assert t.status == "open"
        assert [m.role for m in s.query(ChatMessage).order_by(ChatMessage.id)] == ["me", "claude"]
    r = c.post("/api/assistant/undo", json={"id": acts[0]["id"]})
    assert r.json()["ok"]
    with session_scope(db_path) as s:
        assert s.query(Task).filter_by(title="Rendre dossier CAF").one().status == "dropped"


def test_chat_cannot_move_approved_block_without_proposal(c, db_path, tmp_path, monkeypatch):
    from planner.services import catalog

    with session_scope(db_path) as s:
        catalog.ensure_defaults(s)
        t = Task(title="Maths", category="revision", est_minutes=60, remaining_minutes=60)
        s.add(t)
        s.flush()
        start = (now() + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        b = Block(task_id=t.id, title="Maths", state="approved", start=start, end=start + timedelta(hours=1))
        s.add(b)
        s.flush()
        tid, bid, old = t.id, b.id, b.start
    day = (now() + timedelta(days=2)).strftime("%Y-%m-%d")
    run_atlas = f'"$ATLAS_ROOT/bin/atlas" tasks move {tid} "{day} 18:00" > /dev/null'
    fake(tmp_path, monkeypatch, run_atlas + "\n" + emit(tmp_path, "a", INIT, say("Proposé sur le Desk."), DONE))
    code, ev = stream(c, "move maths to the day after tomorrow 18:00")
    acts = [e for e in ev if e["type"] == "actions"][0]["items"]
    assert [a["status"] for a in acts] == ["proposed"]
    with session_scope(db_path) as s:
        assert s.get(Block, bid).start == old  # unchanged until the user approves on the Desk


def test_chat_ambiguous_asks(c, db_path, tmp_path, monkeypatch):
    fake(tmp_path, monkeypatch, emit(tmp_path, "a", INIT, say("Quelle séance : maths du mardi ou du jeudi ?"), DONE))
    code, ev = stream(c, "j'ai pas fait la séance de maths")
    assert [e for e in ev if e["type"] == "actions"][0]["items"] == []
    assert "?" in "".join(e.get("text", "") for e in ev)


def test_resume_and_new_chat(c, db_path, tmp_path, monkeypatch):
    log = tmp_path / "args"
    fake(tmp_path, monkeypatch, f'for a in "$@"; do echo "[$a]" >> {log}; done\n' + emit(tmp_path, "a", INIT, say("ok"), DONE))
    stream(c, "salut")
    assert "[--resume]" not in log.read_text()
    with session_scope(db_path) as s:
        assert settings.get_kv(s, "chat_session_id") == "sess-42"
    log.write_text("")
    stream(c, "encore")
    assert "[--resume]\n[sess-42]" in log.read_text()
    assert "[--output-format]\n[stream-json]" in log.read_text() and "[--append-system-prompt]" in log.read_text()
    c.post("/api/assistant/new")
    log.write_text("")
    stream(c, "nouveau")
    assert "[--resume]" not in log.read_text()


def test_second_message_while_streaming_is_refused(c, db_path):
    with session_scope(db_path) as s:
        settings.set_kv(s, "chat_busy", now().isoformat())
    code, ev = stream(c, "hello")
    assert code == 409
    assert chat.busy_ok((now() - timedelta(minutes=11)).isoformat(), now())  # stale after 10 min: allowed again
    assert not chat.busy_ok(now().isoformat(), now())
    assert chat.busy_ok(None, now())


def test_busy_flag_cleared_after_a_turn(c, db_path, tmp_path, monkeypatch):
    fake(tmp_path, monkeypatch, emit(tmp_path, "a", INIT, say("ok"), DONE))
    stream(c, "hello")
    with session_scope(db_path) as s:
        assert not settings.get_kv(s, "chat_busy")


@pytest.mark.parametrize("silence", [0.5, 8])
def test_leaving_mid_answer_stops_claude_and_frees_the_chat(db_path, tmp_path, monkeypatch, silence):
    """A page reload mid-answer: free at once, not whenever Python collects the abandoned generator."""
    import asyncio
    import gc

    from planner.web.app import create_app

    end = tmp_path / "ended"
    fake(tmp_path, monkeypatch, emit(tmp_path, "a", INIT, say("one")) + f"\nsleep {silence}\n" + emit(tmp_path, "b", say("two"))
         + f"\nsleep 1\ntouch {end}")
    body = json.dumps({"message": "hello"}).encode()
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1", "method": "POST",
             "scheme": "http", "path": "/api/claude/chat", "raw_path": b"/api/claude/chat", "query_string": b"",
             "root_path": "", "headers": [(b"host", b"localhost"), (b"content-type", b"application/json")],
             "client": ("127.0.0.1", 5000), "server": ("localhost", 80), "state": {}}

    async def go():
        got, asked = asyncio.Event(), []

        async def receive():
            if not asked:
                asked.append(1)
                return {"type": "http.request", "body": body, "more_body": False}
            await got.wait()
            return {"type": "http.disconnect"}

        async def send(msg):
            if b"one" in msg.get("body", b""):
                got.set()

        await asyncio.wait_for(create_app()(scope, receive, send), 4)
        with session_scope(db_path) as s:  # inside the loop: closing it would collect the generator too
            assert not settings.get_kv(s, "chat_busy")

    gc.collect()
    gc.disable()
    try:
        asyncio.run(go())
    finally:
        gc.enable()
    assert not end.exists()


@pytest.mark.parametrize("script", ["exit 1", "echo '{\"type\": \"result\", \"is_error\": true, \"result\": \"usage limit reached\"}'"])
def test_fallback_when_claude_missing_or_limited(c, db_path, tmp_path, monkeypatch, script):
    if script == "exit 1":
        monkeypatch.setenv("CLAUDE_BIN", "/nonexistent/claude")
    else:
        fake(tmp_path, monkeypatch, script)
    code, ev = stream(c, "lighten the busiest day")
    fb = [e for e in ev if e["type"] == "fallback"]
    assert code == 200 and fb and "Claude isn't available" in fb[0]["notice"] and "cards" in fb[0]


def test_fallback_says_whether_the_message_was_saved(c, db_path, monkeypatch):
    from planner.web.app import create_app

    monkeypatch.setenv("CLAUDE_BIN", "/nonexistent/claude")
    msg = "Atlas asked: Gym?\nMy answer: yes"
    fb = [e for e in stream(c, msg)[1] if e["type"] == "fallback"][0]
    assert fb["saved"] is True and "installed" in fb["reason"]
    lan = TestClient(create_app(), base_url="http://localhost", client=("192.168.1.20", 5000))
    fb = [e for e in stream(lan, "just chatting")[1] if e["type"] == "fallback"][0]
    assert fb["saved"] is False
    fb = [e for e in stream(lan, msg)[1] if e["type"] == "fallback"][0]  # Desk answers from the phone are kept
    assert fb["saved"] is True
    with session_scope(db_path) as s:
        assert [m.text for m in s.query(ChatMessage)] == [msg, msg]


def test_long_batch_is_not_cut_and_too_long_is_refused(c, db_path, tmp_path, monkeypatch):
    got = tmp_path / "stdin"
    f = fake(tmp_path, monkeypatch, "")
    f.write_text(f"#!/bin/sh\ncat > {got}\n" + emit(tmp_path, "a", INIT, say("ok"), DONE) + "\n")
    msg = "\n\n".join(f"Atlas asked: {'q' * 299}{i}\nMy answer: {'a' * 1999}{i}" for i in range(3))
    assert stream(c, msg)[0] == 200
    assert got.read_text() == msg
    with session_scope(db_path) as s:
        assert s.query(ChatMessage).filter_by(role="me").one().text == msg
    code, ev = stream(c, "x" * (chat.MAX_MESSAGE + 1))
    assert code == 413 and "too long" in ev[0]["error"]
    assert stream(c, "still free")[0] == 200  # a refused message never leaves the chat busy


def test_chat_only_from_this_mac(db_path, tmp_path, monkeypatch):
    from planner.web.app import create_app

    fake(tmp_path, monkeypatch, emit(tmp_path, "a", INIT, say("ok"), DONE))
    lan = TestClient(create_app(), base_url="http://localhost", client=("192.168.1.20", 5000))
    r = lan.post("/api/claude/chat", json={"message": "hi"})
    ev = [json.loads(x) for x in r.text.splitlines() if x.strip()]
    assert [e["type"] for e in ev if e["type"] == "fallback"] and "this Mac" in ev[0]["notice"]


def test_terminal_argv_has_memory_prompt_no_bypass(db_path, tmp_path, monkeypatch):
    from planner.services import memory
    from planner.terminal import bridge

    f = fake(tmp_path, monkeypatch, "")
    with session_scope(db_path) as s:
        memory.add(s, "Prefers mornings", "study")
    argv = bridge.claude_argv()
    assert argv[0] == str(f) and "--append-system-prompt" in argv
    assert "Prefers mornings" in argv[argv.index("--append-system-prompt") + 1]
    assert not any("dangerously" in a or "bypass" in a for a in argv)
    assert bridge.claude_argv("continue")[1] == "--continue"


def test_widget_has_new_chat_and_desk_answers_go_to_chat(c):
    page = c.get("/").text
    assert "data-new" in page and "assistant.js?v=4" in page
    assert "Atlas's Claude" in page
    js = c.get("/static/assistant.js").text
    assert "/api/claude/chat" in js and "/api/assistant/undo" in js and "data-chat-answer" in js


def test_a_turn_never_clears_another_turns_busy_flag(db_path, monkeypatch):
    from planner.timeutil import today

    monkeypatch.setenv("CLAUDE_BIN", "/nonexistent/claude")
    with session_scope(db_path) as s:
        settings.set_kv(s, chat.BUSY_KEY, "second")
    list(chat.turn("hello", "t1", today(), flag="first"))
    with session_scope(db_path) as s:
        assert settings.get_kv(s, chat.BUSY_KEY) == "second"
    list(chat.turn("hello", "t2", today(), flag="second"))
    with session_scope(db_path) as s:
        assert not settings.get_kv(s, chat.BUSY_KEY)
