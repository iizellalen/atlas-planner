"""The corner chat widget and its endpoints (the AI is faked or off; no network)."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select
from test_web import client, demo_db  # noqa: F401  (fixtures)

from planner.db import session_scope
from planner.llm import adapter
from planner.models import Block, Task
from planner.timeutil import today, week_start

NEXT = week_start(today()) + timedelta(days=7)


def _n(demo_db):  # noqa: F811
    with session_scope(demo_db) as s:
        return s.scalar(select(func.count(Block.id))), s.scalar(select(func.count(Task.id)))


def test_widget_is_on_every_page(client):  # noqa: F811
    for path in ("/", "/week", "/today"):
        page = client.get(path).text
        assert 'id="assistant"' in page and "assistant.js" in page and "Optimise my week" in page


def test_chat_returns_cards_and_writes_nothing_then_apply(client, demo_db):  # noqa: F811
    adapter.set_llm(adapter.Off())
    try:
        before = _n(demo_db)
        r = client.post("/api/assistant/chat", json={"ws": NEXT.isoformat(), "chip": "optimise", "history": []}).json()
        assert r["source"] == "heuristic" and "reply" in r and isinstance(r["cards"], list)
        assert _n(demo_db) == before
        ok = [c for c in r["cards"] if c["ok"]]
        if ok:  # the demo week may already be full
            out = client.post("/api/assistant/apply", json={"ws": NEXT.isoformat(), "action": ok[0]["action"]}).json()
            assert out["ok"], out
            assert _n(demo_db)[0] == before[0] + 1
        bad = client.post("/api/assistant/apply", json={"ws": NEXT.isoformat(), "action": {"type": "nope"}}).json()
        assert not bad["ok"] and bad["reason"]
    finally:
        adapter.set_llm(None)


def test_assistant_settings_tab_saves(client, demo_db):  # noqa: F811
    from planner import settings

    assert "Gemini model" in client.get("/settings?tab=assistant").text
    client.post("/settings/assistant", data={"assistant_enabled": "1", "model_gemini": "gemini-3.8-flash",
                                             "model_groq": "bad model; rm", "assistant_max_actions": "4"})
    with session_scope(demo_db) as s:
        m = settings.get(s, "llm_models")
        assert m["gemini"] == "gemini-3.8-flash" and m["groq"] == "openai/gpt-oss-20b"  # invalid name ignored
        assert settings.get(s, "assistant_max_actions") == 4 and not settings.get(s, "llm_ollama_fallback")
