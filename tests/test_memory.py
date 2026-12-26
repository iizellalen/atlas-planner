"""Step 3: Atlas's memory about the user (atlas memory, Memory page, seed, paste)."""

from __future__ import annotations

import contextlib
import io
import json

import pytest

from planner import cli
from planner.models import MemoryFact
from planner.services import memory


@pytest.fixture()
def s(session):
    return session


def run(db_path, *argv, env=None, monkeypatch=None):
    if env and monkeypatch:
        for k, v in env.items():
            monkeypatch.setenv(k, v)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cli.main(["--db", str(db_path), *argv])
    return code, json.loads(buf.getvalue())


def test_memory_add_edit_forget_needs_yes(db_path, monkeypatch):
    monkeypatch.delenv("ATLAS_ORIGIN", raising=False)
    code, out = run(db_path, "memory", "add", "Skips gym on Thursdays after TP", "--topic", "gym")
    assert code == 0
    fid = out["fact"]["id"]
    assert out["fact"]["source"] == "me" and out["fact"]["topic"] == "gym"
    code, out = run(db_path, "memory", "edit", str(fid), "Skips gym on Thursdays after a long TP")
    assert out["fact"]["text"] == "Skips gym on Thursdays after a long TP"
    code, out = run(db_path, "memory", "forget", str(fid))
    assert code == 1 and "--yes" in out["error"]
    code, out = run(db_path, "memory", "forget", str(fid), "--yes")
    assert code == 0
    code, out = run(db_path, "memory", "show")
    assert all(f["id"] != fid for topic in out["facts"].values() for f in topic)


def test_memory_source_from_origin(db_path, monkeypatch):
    code, out = run(db_path, "memory", "add", "IE revision needs 2 h blocks", env={"ATLAS_ORIGIN": "chat:abc"},
                    monkeypatch=monkeypatch)
    assert out["fact"]["source"] == "chat"
    code, out = run(db_path, "memory", "add", "x", env={"ATLAS_ORIGIN": "think:7"}, monkeypatch=monkeypatch)
    assert out["fact"]["source"] == "planning run"


def test_seed_once_from_file_and_prefs(s, tmp_path):
    f = tmp_path / "mem.md"
    f.write_text("# Someone\n\n## Preferences\n\n[2026-10-31] - Tools should cost €0/month.\n"
                 "[unknown] - No standing instructions.\n\n## Career\n\n[2026-11-20] - Goal: quant / finance.\n")
    memory.seed(s, f)
    memory.seed(s, f)
    texts = [x.text for x in s.query(MemoryFact)]
    assert texts.count("Tools should cost €0/month.") == 1
    assert "Goal: quant / finance." in texts
    assert any("before courses" in t for t in texts) and any("Half done" in t for t in texts)
    topics = {x.text: x.topic for x in s.query(MemoryFact)}
    assert topics["Tools should cost €0/month."] == "prefs" and topics["Goal: quant / finance."] == "career"
    assert all(x.source == "import" and x.status == "kept" for x in s.query(MemoryFact))


def test_seed_without_file_still_adds_prefs(s, tmp_path):
    memory.seed(s, tmp_path / "missing.md")
    assert s.query(MemoryFact).count() >= 4


def test_paste_fallback_one_proposal_per_line(s, monkeypatch):
    monkeypatch.setenv("CLAUDE_BIN", "/nonexistent/claude")
    got = memory.propose_from_paste(s, "Il dort mal avant les DS\n\n- Préfère réviser le matin\n")
    assert [f.text for f in got] == ["Il dort mal avant les DS", "Préfère réviser le matin"]
    assert all(f.status == "proposed" and f.source == "paste" for f in got)
    assert memory.as_prompt(s) == ""  # proposals aren't facts until kept


def test_as_prompt_groups_and_caps(s):
    memory.add(s, "a" * 50, "study")
    memory.add(s, "b" * 50, "gym")
    p = memory.as_prompt(s)
    assert "study" in p and "gym" in p
    for i in range(300):
        memory.add(s, f"fact {i} " + "x" * 40, "prefs")
    assert len(memory.as_prompt(s, limit_chars=2000)) <= 2000


def test_memory_page_keep_reject_delete(db_path):
    from fastapi.testclient import TestClient

    from planner.db import session_scope
    from planner.web.app import create_app

    with session_scope(db_path) as s:
        memory.add(s, "Kept fact", "prefs")
        memory.add(s, "Proposed fact", "", source="paste", status="proposed")
        memory.add(s, "Bad fact", "", source="paste", status="proposed")
    c = TestClient(create_app(), base_url="http://localhost", client=("127.0.0.1", 5000))
    page = c.get("/memory").text
    assert "Kept fact" in page and "Proposed fact" in page
    with session_scope(db_path) as s:
        ids = {f.text: f.id for f in s.query(MemoryFact)}
    c.post(f"/memory/{ids['Proposed fact']}/keep")
    c.post(f"/memory/{ids['Bad fact']}/reject")
    c.post(f"/memory/{ids['Kept fact']}/edit", data={"text": "Kept fact, edited"})
    c.post("/memory/add", data={"text": "Typed by hand", "topic": "study"})
    with session_scope(db_path) as s:
        st = {f.text: f.status for f in s.query(MemoryFact) if f.source != "import"}
    assert st == {"Kept fact, edited": "kept", "Proposed fact": "kept", "Bad fact": "rejected", "Typed by hand": "kept"}
    c.post(f"/memory/{ids['Proposed fact']}/forget")
    with session_scope(db_path) as s:
        assert s.get(MemoryFact, ids["Proposed fact"]).status == "forgotten"
    assert "/memory" in c.get("/more").text
