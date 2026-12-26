"""Embedded Claude terminal: who may connect, the pty bridge, `claude -p`. No real claude is run."""

from __future__ import annotations

import json
import os
import stat
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from planner import config
from planner.terminal import bridge, run, security
from planner.terminal import claude as claude_mod

LOCAL = ("127.0.0.1", 5000)
BASE = "http://127.0.0.1:8000"
ORIGIN = {"origin": BASE}


@pytest.fixture()
def tdata(tmp_path, monkeypatch, db_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "current_mode", lambda: "demo")
    monkeypatch.delenv("PLANNNER_HOST", raising=False)
    monkeypatch.delenv("ATLAS_TERMINAL", raising=False)
    # a fake "claude": prints a banner, then echoes what you type (cat in a pty echoes too)
    monkeypatch.setattr(bridge, "claude_argv", lambda mode="new": ["/bin/sh", "-c", f"echo READY-{mode}; exec cat"])
    yield tmp_path
    bridge.kill_all()


class Client(TestClient):
    def ws(self, **kw):
        """websocket_connect ignores base_url (it uses ws://testserver): give it the full URL."""
        return self.websocket_connect(str(self.base_url).replace("http", "ws", 1).rstrip("/") + "/ws/terminal", **kw)


def make_client(**kw) -> Client:
    from planner.web.app import create_app

    return Client(create_app(), base_url=kw.pop("base_url", BASE), client=kw.pop("client", LOCAL))


def protos(tok: str | None = None):
    return [security.SUBPROTOCOL, security.TOKEN_PREFIX + (tok if tok is not None else security.token())]


def read_until(ws, needle: str, limit: int = 50) -> str:
    seen = ""
    for _ in range(limit):
        m = ws.receive_json()
        if m["type"] == "output":
            seen += m["data"]
            if needle in seen:
                return seen
        elif m["type"] in ("exit", "error", "missing"):
            break
    raise AssertionError(f"{needle!r} not in {seen!r}")


# ---------------------------------------------------------------- refusals
def test_token_file_is_private_and_stable(tdata):
    tok = security.token()
    f = config.DATA_DIR / security.TOKEN_FILE_NAME
    assert len(tok) == 64 and security.token() == tok
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert security.token_ok(tok) and not security.token_ok("x" * 64) and not security.token_ok(None)


@pytest.mark.parametrize("case", ["no_token", "wrong_token", "no_origin", "other_origin", "remote_client",
                                  "proxied", "other_host"])
def test_websocket_refused(tdata, case):
    kw, headers, sub = {}, dict(ORIGIN), protos()
    if case == "no_token":
        sub = [security.SUBPROTOCOL]
    elif case == "wrong_token":
        sub = protos("0" * 64)
    elif case == "no_origin":
        headers = {}
    elif case == "other_origin":
        headers = {"origin": "https://evil.example"}
    elif case == "remote_client":
        kw["client"] = ("192.168.1.20", 5000)
    elif case == "proxied":
        headers["x-forwarded-for"] = "100.64.0.7"
    elif case == "other_host":
        kw["base_url"] = "http://my-mac.tail1234.ts.net"
        headers = {"origin": "http://my-mac.tail1234.ts.net"}
    c = make_client(**kw)
    with pytest.raises(WebSocketDisconnect) as e:
        with c.ws(subprotocols=sub, headers=headers):
            pass
    assert e.value.code == 1008
    assert not bridge.SESSIONS  # nothing was started


def test_non_loopback_host_disables_the_routes(tdata, monkeypatch):
    monkeypatch.setenv("PLANNNER_HOST", "0.0.0.0")
    assert not security.enabled()
    c = make_client()
    with pytest.raises(WebSocketDisconnect):
        with c.ws(subprotocols=protos(), headers=dict(ORIGIN)):
            pass
    r = c.post("/api/claude/run", json={"action": "replan"}, headers={"x-atlas-token": security.token()})
    assert r.status_code in (404, 405)  # not registered at all
    page = c.get("/terminal")
    assert page.status_code == 200 and "Terminal is off" in page.text and security.token() not in page.text


def test_page_gives_the_token_only_on_this_mac(tdata):
    local = make_client(base_url="http://localhost:8000")
    assert security.token() in local.get("/terminal").text
    assert local.get("/terminal").headers["cache-control"] == "no-store"


# ---------------------------------------------------------------- the bridge
def test_session_echo_resize_and_reattach(tdata):
    c = make_client()
    with c.ws(subprotocols=protos(), headers=dict(ORIGIN)) as ws:
        ws.send_text(json.dumps({"type": "hello", "session": None, "mode": "attach", "cols": 100, "rows": 30}))
        hello = ws.receive_json()
        assert hello["type"] == "session" and not hello["resumed"]
        sid = hello["id"]
        read_until(ws, "READY-new")
        ws.send_text(json.dumps({"type": "resize", "cols": 120, "rows": 40}))
        ws.send_text(json.dumps({"type": "input", "data": "hello atlas\r"}))
        read_until(ws, "hello atlas")
        pid = bridge.SESSIONS[sid].pid
    # socket closed: the process is still there (10-minute grace), then we reattach
    sess = bridge.get(sid)
    assert sess is not None and sess.expiry is not None
    os.kill(pid, 0)  # still alive
    with c.ws(subprotocols=protos(), headers=dict(ORIGIN)) as ws:
        ws.send_text(json.dumps({"type": "hello", "session": sid, "mode": "attach", "cols": 80, "rows": 24}))
        hello = ws.receive_json()
        assert hello == {"type": "session", "id": sid, "resumed": True}
        assert "hello atlas" in ws.receive_json()["data"]  # the replay
        assert sess.expiry is None
        ws.send_text(json.dumps({"type": "kill"}))
        for _ in range(50):
            m = ws.receive_json()
            if m["type"] == "exit":
                break
        assert m["type"] == "exit"
    assert bridge.get(sid) is None


def test_restart_kills_the_old_session(tdata):
    c = make_client()
    with c.ws(subprotocols=protos(), headers=dict(ORIGIN)) as ws:
        ws.send_text(json.dumps({"type": "hello", "mode": "attach"}))
        old = ws.receive_json()["id"]
    with c.ws(subprotocols=protos(), headers=dict(ORIGIN)) as ws:
        ws.send_text(json.dumps({"type": "hello", "session": old, "mode": "continue"}))
        new = ws.receive_json()["id"]
        read_until(ws, "READY-continue")
    assert new != old
    for _ in range(50):
        if bridge.get(old) is None:
            break
        time.sleep(0.05)
    assert bridge.get(old) is None


def test_missing_claude_explains_how_to_install(tdata, monkeypatch):
    monkeypatch.setattr(bridge, "claude_argv", lambda mode="new": None)
    with make_client().ws(subprotocols=protos(), headers=dict(ORIGIN)) as ws:
        ws.send_text(json.dumps({"type": "hello"}))
        m = ws.receive_json()
    assert m["type"] == "missing" and "install" in m["message"]


def test_real_command_has_no_permission_bypass(db_path, monkeypatch, tmp_path):  # db_path: no real memory facts
    fake = tmp_path / "claude"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setenv("CLAUDE_BIN", str(fake))
    assert bridge.claude_argv() == [str(fake)]
    assert bridge.claude_argv("continue") == [str(fake), "--continue"]
    assert not any("dangerously" in a for a in bridge.claude_argv() + run.ALLOWED_TOOLS)


def test_child_env_drops_dotenv_secrets(monkeypatch):
    monkeypatch.setattr(claude_mod, "dotenv_values", lambda path: {"EMAIL_1_PASSWORD": "x", "ADE_ICS_URL": "y"})
    monkeypatch.setenv("EMAIL_1_PASSWORD", "secret")
    monkeypatch.setenv("ADE_ICS_URL", "https://secret")
    monkeypatch.setenv("CLAUDECODE", "1")
    env = claude_mod.child_env()
    assert "EMAIL_1_PASSWORD" not in env and "ADE_ICS_URL" not in env and "CLAUDECODE" not in env
    assert env["TERM"] == "xterm-256color" and env["PATH"].split(os.pathsep)[0] == str(config.ROOT / "bin")


# ---------------------------------------------------------------- POST /api/claude/run + claude -p
def test_api_needs_the_token_and_this_mac(tdata, monkeypatch):
    monkeypatch.setattr(run, "run_preset", lambda name: {"ok": True, "output": f"ran {name}"})
    c = make_client()
    tok = {"x-atlas-token": security.token()}
    assert c.post("/api/claude/run", json={"action": "replan"}).status_code == 403
    assert c.post("/api/claude/run", json={"action": "replan"}, headers={"x-atlas-token": "nope"}).status_code == 403
    remote = make_client(client=("192.168.1.20", 5000))
    assert remote.post("/api/claude/run", json={"action": "replan"}, headers=tok).status_code == 403
    r = c.post("/api/claude/run", json={"action": "replan"}, headers={**tok, **ORIGIN})
    assert r.status_code == 200 and r.json() == {"ok": True, "output": "ran replan"}
    assert c.post("/api/claude/run", json={}, headers=tok).status_code == 400


def _fake_claude(tmp_path, body: str):
    fake = tmp_path / "claude"
    fake.write_text("#!/bin/sh\n" + body + "\n")
    fake.chmod(0o755)
    return fake


def test_run_prompt_passes_the_prompt_and_allowlist(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_BIN", str(_fake_claude(tmp_path, 'pwd; for a in "$@"; do echo "[$a]"; done')))
    res = run.run_prompt("hello")
    assert res["ok"] and res["output"].splitlines()[0] == str(config.ROOT)
    assert "[-p]" in res["output"] and "[hello]" in res["output"] and "[Bash(atlas replan:*)]" in res["output"]


def test_run_prompt_times_out(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_BIN", str(_fake_claude(tmp_path, "sleep 30")))
    t0 = time.monotonic()
    res = run.run_prompt("hi", timeout=1)
    assert res["timed_out"] and not res["ok"] and time.monotonic() - t0 < 10


def test_debrief_is_saved_and_plists_are_only_written(tdata, monkeypatch):
    monkeypatch.setattr(run, "run_preset", lambda name: {"ok": True, "output": "3 things today"})
    run.debrief("morning")
    assert "3 things today" in run.latest_debriefs()[0]["text"]
    paths = run.make_plists()
    assert len(paths) == 3 and all(p.startswith(str(config.DATA_DIR)) for p in paths)
    import plistlib

    pl = plistlib.loads(open(paths[0], "rb").read())
    assert pl["ProgramArguments"][-3:] == ["planner.terminal.run", "debrief", "morning"]
    assert pl["StartCalendarInterval"] == {"Hour": 7, "Minute": 15}
