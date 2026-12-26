"""Phase 3: the planner assistant (corner chat). The model only PROPOSES actions; every action is
validated with the same validator as drag and drop, and nothing is applied without your click."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from conftest import at

from planner import settings
from planner.llm import adapter
from planner.models import Block, Event, Task
from planner.services import assistant, catalog

WS = date(2026, 12, 7)  # Monday
NOW = at(date(2026, 12, 5), "12:00")


class FakeLLM:
    """Stands in for Gemini / Groq / Ollama: returns a canned answer and records what it was sent."""

    name = "fake"

    def __init__(self, answer, error=""):
        self.answer, self.last_error, self.prompts = answer, "", []
        self._error = error

    def complete(self, prompt, system="", want_json=False):
        self.prompts.append(prompt)
        self.last_error = self._error
        if self.answer is None:
            return None
        return self.answer if isinstance(self.answer, str) else json.dumps(self.answer)


@pytest.fixture()
def week(session):
    catalog.ensure_defaults(session)
    session.add(Event(source="ade", uid="c1", title="Physique CM", kind="CM", start=at(WS, "14:00"),
                      end=at(WS, "16:00"), is_fixed=True))
    t = Task(title="DM physique", category="homework", subject="Physique", est_minutes=120, remaining_minutes=120,
             base_priority=3, deadline=at(WS + timedelta(days=3), "23:59"))
    session.add(t)
    session.flush()
    b = Block(task_id=t.id, start=at(WS, "19:30"), end=at(WS, "20:30"), state="approved", kind="homework",
              title="DM physique")
    session.add(b)
    session.flush()
    yield session, t, b
    adapter.set_llm(None)


def _counts(s):
    return s.query(Task).count(), s.query(Block).count(), [(b.id, b.start, b.end) for b in s.query(Block)]


def test_valid_action_is_a_card_then_applied_through_the_validator(week):
    s, t, _ = week
    adapter.set_llm(FakeLLM({"reply": "Here you go.", "actions": [
        {"type": "add_item", "title": "Emails", "category": "admin", "minutes": 30, "day": "2026-12-08",
         "start": "18:00", "why": "A short admin slot before dinner."}]}))
    before = _counts(s)
    res = assistant.chat(s, WS, "add a 30-min email session tuesday 18:00", now_dt=NOW)
    assert res.source == "fake" and len(res.cards) == 1
    card = res.cards[0]
    assert card.ok, card.reason
    assert "Emails" in card.text and card.why == "A short admin slot before dinner."
    assert _counts(s) == before  # nothing applied without a click
    out = assistant.apply(s, WS, card.action, now_dt=NOW)
    assert out.ok, out.reason
    b = s.query(Block).filter_by(title="Emails").one()
    assert b.state == "proposed" and b.pinned and b.start == at(date(2026, 12, 8), "18:00")
    assert out.undo["type"] == "add" and out.undo["block"] == b.id


def test_invalid_actions_are_rejected_with_a_reason(week):
    s, t, b = week
    adapter.set_llm(FakeLLM({"reply": "ok", "actions": [
        {"type": "move_block", "block_id": b.id, "day": "2026-12-07", "start": "14:30", "why": "x"},  # in a class
        {"type": "delete_everything", "why": "x"},  # not in the schema
        {"type": "add_item", "title": "", "minutes": "lots", "day": "monday", "start": "25:00"},  # bad fields
        {"type": "move_block", "block_id": 99999, "day": "2026-12-08", "start": "18:00"},  # unknown block
    ]}))
    res = assistant.chat(s, WS, "move the physics session to Monday 14:30", now_dt=NOW)
    reasons = [c.reason for c in res.cards]
    assert not any(c.ok for c in res.cards)
    assert "fixed event" in reasons[0]
    assert "Unknown action" in reasons[1]
    assert reasons[2] and reasons[3]
    before = _counts(s)
    out = assistant.apply(s, WS, res.cards[0].action, now_dt=NOW)  # re-validated on apply, too
    assert not out.ok and "fixed event" in out.reason
    assert _counts(s) == before


def test_garbage_from_the_model_is_ignored(week):
    s, _, _ = week
    adapter.set_llm(FakeLLM("I think you should relax :)"))
    res = assistant.chat(s, WS, "Optimise my week", chip="optimise", now_dt=NOW)
    assert res.source == "heuristic" and res.notice


def test_provider_failure_falls_back_to_the_heuristic(week):
    s, t, _ = week
    adapter.set_llm(FakeLLM(None, error="rate_limit"))
    before = _counts(s)
    res = assistant.chat(s, WS, "Optimise my week", chip="optimise", now_dt=NOW)
    assert res.source == "heuristic"
    assert "limit" in res.notice.lower()
    # the deterministic fallback still proposes valid placements for unplanned work (DM: 60 min left)
    assert res.cards and all(c.ok for c in res.cards)
    assert all(c.action["type"] in ("place_task", "add_item") for c in res.cards)
    assert _counts(s) == before
    again = assistant.chat(s, WS, "Optimise my week", chip="optimise", now_dt=NOW)
    assert [c.action for c in again.cards] == [c.action for c in res.cards]  # deterministic


def test_off_provider_uses_rules_for_quick_changes(week):
    s, _, b = week
    adapter.set_llm(adapter.Off())
    res = assistant.chat(s, WS, "move DM physique to thursday 20:00", now_dt=NOW)
    assert res.source == "heuristic"
    assert [c.action["type"] for c in res.cards] == ["move_block"]
    assert res.cards[0].ok and res.cards[0].needs_confirm  # approved block: the click is the approval
    res = assistant.chat(s, WS, "add a 30-min email session tuesday morning", now_dt=NOW)
    assert res.cards and res.cards[0].action["type"] == "add_item" and res.cards[0].action["minutes"] == 30


def test_optimise_does_not_move_approved_blocks_for_a_tiny_gain(week):
    s, _, b = week
    settings.set_(s, "replan_min_gain_min", 30)
    adapter.set_llm(FakeLLM({"reply": "Tidier.", "actions": [
        {"type": "move_block", "block_id": b.id, "day": "2026-12-08", "start": "19:30", "why": "Looks nicer."}]}))
    res = assistant.chat(s, WS, "Optimise my week", chip="optimise", now_dt=NOW)
    assert not res.cards[0].ok and "30 min" in res.cards[0].reason


def test_only_this_weeks_planning_data_is_sent(week):
    s, _, _ = week
    fake = FakeLLM({"reply": "ok", "actions": []})
    adapter.set_llm(fake)
    assistant.chat(s, WS, "hello", history=[{"role": "user", "text": "x" * 5000}] * 30, now_dt=NOW)
    prompt = fake.prompts[-1]
    ctx = json.loads(prompt.split("WEEK JSON:\n", 1)[1].split("\n\nCONVERSATION", 1)[0])
    assert set(ctx) == {"week", "now", "fixed", "blocks", "tasks", "settings", "load"}
    assert len(prompt) < 20000  # history trimmed, no whole database


def test_estimates_use_the_ai_when_valid_else_the_heuristic(week):
    s, _, _ = week
    adapter.set_llm(FakeLLM({"minutes": 25}))
    assert assistant.estimate(s, "Fill in the CAF form", "admin") == (25, "ai")
    adapter.set_llm(FakeLLM({"minutes": "a while"}))
    m, src = assistant.estimate(s, "Fill in the CAF form", "admin")
    assert src == "heuristic" and m % 5 == 0
    adapter.set_llm(adapter.Off())
    assert assistant.estimate(s, "Reply to email", "admin") == (15, "heuristic")


# --------------------------------------------------------------------------- providers (no network: requests faked)
class _Resp:
    def __init__(self, status, payload):
        self.status_code, self._p = status, payload

    def raise_for_status(self):
        import requests

        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def json(self):
        return self._p


def test_rate_limit_is_reported_and_the_chain_falls_back_to_ollama(monkeypatch):
    calls = []

    def fake_post(url, **kw):
        calls.append((url, kw.get("json", {})))
        if "generativelanguage" in url:
            return _Resp(429, {})
        return _Resp(200, {"message": {"content": '{"minutes": 20}'}})

    monkeypatch.setattr(adapter.requests, "post", fake_post)
    g = adapter.Gemini("k", "gemini-3.5-flash-lite")
    assert g.complete("hi") is None and g.last_error == "rate_limit"
    chain = adapter.Chain([g, adapter.Ollama("http://localhost:11434", "llama3.2:3b")])
    assert chain.complete("hi", want_json=True) == '{"minutes": 20}' and chain.name == "ollama"
    assert calls[-1][0] == "http://localhost:11434/api/chat" and calls[-1][1]["format"] == "json"


def test_offline_ollama_is_reported(monkeypatch):
    import requests

    def boom(url, **kw):
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(adapter.requests, "post", boom)
    o = adapter.Ollama("http://localhost:11434", "llama3.2:3b")
    assert o.complete("hi") is None and o.last_error == "offline"


def test_provider_and_models_come_from_env_and_settings(session, monkeypatch):
    adapter.set_llm(None)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("LLM_MODEL", raising=False)
    llm = adapter.get_llm(session)
    assert llm.name == "gemini" and llm.model == settings.get(session, "llm_models")["gemini"]
    settings.set_(session, "llm_ollama_fallback", True)
    assert isinstance(adapter.get_llm(session), adapter.Chain)
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    assert adapter.get_llm(session).name == "ollama"
