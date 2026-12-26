"""Tech brief: catch-up windows, a fake `claude` (ok / bad JSON → retry → raw / timeout), lock, page, CLI."""

from __future__ import annotations

import json
from datetime import date, time

import pytest

from planner import config, settings
from planner.db import session_scope
from planner.models import TechBrief
from planner.terminal import brief
from planner.timeutil import local_dt
from tests.test_newsletters import SUBSTACK, store
from tests.test_think import _fake, _result

SUN, MON, TUE = date(2026, 12, 6), date(2026, 12, 7), date(2026, 12, 8)
ANSWER = {"sections": {"top": [{"title": "Big model ships", "summary": "Two lines.", "why_it_matters": "Try it.",
                                "url": "https://example.com/a", "source": "The Verge"},
                               {"title": "No link, dropped", "summary": "x", "url": ""}],
                       "launches": [{"title": "Tool X", "url": "https://example.com/x", "source": "HN"}],
                       "newsletters": [{"title": "From TLDR", "url": "https://tldr.tech/1", "source": "TLDR AI",
                                        "from_newsletter": True}]}}


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")


def at(d, hhmm):
    h, m = hhmm.split(":")
    return local_dt(d, time(int(h), int(m)))


@pytest.mark.parametrize("when, have, want", [
    (at(TUE, "06:59"), set(), None),
    (at(TUE, "07:00"), set(), ("daily", TUE)),
    (at(TUE, "12:59"), set(), ("daily", TUE)),  # Mac woke late: caught up
    (at(TUE, "13:00"), set(), None),  # too late: skipped that day
    (at(TUE, "09:00"), {("daily", TUE)}, None),  # already ran (even if it failed)
    (at(SUN, "18:00"), {("daily", SUN)}, ("weekly", SUN)),
    (at(MON, "11:59"), {("daily", SUN)}, ("weekly", SUN)),  # weekly catch-up until Monday 12:00
    (at(MON, "12:00"), {("daily", MON)}, None),
    (at(MON, "08:00"), {("weekly", SUN)}, ("daily", MON)),
])
def test_catch_up_windows(when, have, want):
    assert brief.due(when, "07:00", "sun", "18:00", have) == want


def test_run_ok_saves_json_and_text(db_path, tmp_path, monkeypatch):
    log = tmp_path / "args"
    with session_scope(db_path) as s:
        store(s, SUBSTACK)
    _fake(tmp_path, monkeypatch, f'for a in "$@"; do echo "[$a]" >> {log}; done; cat > {tmp_path}/stdin; '
                                 + _result(json.dumps(ANSWER)).replace("cat > /dev/null; ", ""))
    bid = brief.execute("daily", target=str(db_path), now_dt=at(TUE, "07:01"))
    with session_scope(db_path) as s:
        b = s.get(TechBrief, bid)
        assert b.status == "ok" and [i["title"] for i in b.json["sections"]["top"]] == ["Big model ships"]
        assert not settings.get_kv(s, brief.LOCK_KEY)
    args = log.read_text()
    assert "[WebSearch,WebFetch]" in args and "[--tools]\n[]\n" in args and "dangerously" not in args
    assert "OpenAI ships a new model" in (tmp_path / "stdin").read_text()  # the newsletter went in, by stdin
    assert "Big model ships" in (config.DATA_DIR / "briefs" / f"daily-{TUE}.txt").read_text()


@pytest.mark.parametrize("kind", ["daily", "weekly"])
def test_the_web_run_never_sees_newsletters(db_path, monkeypatch, kind):
    """A hostile newsletter can't make Claude open a link: whoever reads it has no tools."""
    runs = []

    def fake(extra, prompt, timeout, origin, tools_kind="think", model="", resume=None, env_extra=None):
        runs.append((tools_kind, prompt))
        return {"ok": True, "text": json.dumps(ANSWER), "session_id": "s", "duration_s": 1.0, "error": ""}

    monkeypatch.setattr(brief.tools, "run_json", fake)
    with session_scope(db_path) as s:
        store(s, SUBSTACK)
        s.add(TechBrief(kind="daily", for_date=MON, status="ok", json={"sections": {
            "newsletters": [{"title": "PLANTED", "url": "https://evil.example/", "summary": ""}]}}))
    bid = brief.execute(kind, target=str(db_path), now_dt=at(TUE, "07:01"))
    assert [k for k, _ in runs] == ["brief", "none"]
    assert "OpenAI ships a new model" not in runs[0][1] and "PLANTED" not in runs[0][1]
    assert "OpenAI ships a new model" in runs[1][1] and "Big model ships" in runs[1][1]  # what to skip
    with session_scope(db_path) as s:
        sections = s.get(TechBrief, bid).json["sections"]
        assert [i["title"] for i in sections["newsletters"]] == ["From TLDR"] and "top" in sections


def test_bad_json_retries_once_then_raw(db_path, tmp_path, monkeypatch):
    count = tmp_path / "n"
    _fake(tmp_path, monkeypatch, f"echo x >> {count}; " + _result("Here is the brief, sorry no JSON"))
    bid = brief.execute("daily", target=str(db_path), now_dt=at(TUE, "07:01"))
    assert len(count.read_text().split()) == 2
    with session_scope(db_path) as s:
        b = s.get(TechBrief, bid)
        assert b.status == "partial" and "sorry no JSON" in b.raw


def test_timeout_fails_and_releases_lock(db_path, tmp_path, monkeypatch):
    monkeypatch.setattr(brief, "TIMEOUT_S", 1)
    _fake(tmp_path, monkeypatch, "sleep 5")
    bid = brief.execute("daily", target=str(db_path), now_dt=at(TUE, "07:01"))
    with session_scope(db_path) as s:
        b = s.get(TechBrief, bid)
        assert b.status == "failed" and "Timed out" in b.error and not settings.get_kv(s, brief.LOCK_KEY)


def test_lock_one_at_a_time(session):
    now_dt = at(TUE, "07:00")
    assert brief.maybe_brief(session, now_dt) == "daily"
    assert brief.maybe_brief(session, at(TUE, "07:05")) is None  # still running


def test_page_and_cli(db_path, capsys):
    from tests.test_review_fixes import client as make_client
    from tests.test_review_fixes import run

    client = make_client()
    with session_scope(db_path) as s:
        s.add(TechBrief(kind="daily", for_date=TUE, status="ok", json=brief.parse_answer(json.dumps(ANSWER), "daily")))
        s.add(TechBrief(kind="weekly", for_date=SUN, status="failed", error="usage limit"))
        store(s, SUBSTACK)
    page = client.get("/brief/tech").text
    assert "Big model ships" in page and "TLDR AI" in page and "OpenAI ships a new model" in page
    assert "Big model ships" in client.get("/brief/tech?q=model").text
    assert "usage limit" in client.get("/brief/tech?kind=weekly").text
    assert [b["kind"] for b in run(db_path, "brief", "list")[1]["briefs"]] == ["daily", "weekly"]
    assert run(db_path, "brief", "show", "--date", str(TUE))[1]["brief"]["sections"]["top"][0]["url"] == "https://example.com/a"
    nl = run(db_path, "newsletters", "list", "--days", "3650")[1]["newsletters"]
    assert nl and "body" not in nl[0] and nl[0]["category"] == "tech"
    assert run(db_path, "newsletters", "mark", str(nl[0]["id"]), "not")[1]["newsletter"] is False
