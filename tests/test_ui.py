"""UI redesign: light / dark theme (a cookie per device, no JavaScript needed) and the Desk briefing."""

from __future__ import annotations

from fastapi.testclient import TestClient

from planner import config, settings
from planner.db import session_scope
from planner.services import demo


def _client(db_path, monkeypatch):
    monkeypatch.setattr(config, "current_mode", lambda: "demo")
    with session_scope(db_path) as s:
        demo.load_demo(s)
        settings.set_kv(s, "demo_loaded", True)
    from planner.web.app import create_app

    return TestClient(create_app(), base_url="http://localhost", client=("127.0.0.1", 5000))


def test_theme_switch_is_remembered_per_device(db_path, monkeypatch):
    c = _client(db_path, monkeypatch)
    assert 'data-theme="dark"' in c.get("/").text  # dark by default
    r = c.post("/theme", data={"theme": "light"}, headers={"referer": "http://localhost/more"})
    assert r.url.path == "/more" and 'data-theme="light"' in r.text and "🌙 Dark theme" in r.text
    c.post("/theme", data={"theme": "anything"})
    assert 'data-theme="dark"' in c.get("/").text  # only "light" or "dark"


def test_desk_briefing_and_a11y_basics(db_path, monkeypatch):
    page = _client(db_path, monkeypatch).get("/").text
    assert 'class="brief"' in page and ("Good morning" in page or "Good afternoon" in page or "Good evening" in page)
    assert 'href="#main"' in page and 'id="main"' in page  # skip link
    assert 'aria-label="Tabs"' in page and "Quick capture" in page


def test_old_plannner_list_is_still_the_apps_own_after_the_rename(session):
    """Renamed to Atlas: items in the old "Plannner" list are never shown as "your new reminders"."""
    from planner.sync.base import REMINDER, ItemSpec
    from planner.sync.fake import FakeStore
    from planner.sync.runner import SyncReport, _read_inbox

    assert settings.get(session, "apple_list_name") == "Atlas"
    store = FakeStore()
    for name, title in (("Plannner", "old block"), ("Atlas", "new block"), ("Courses", "acheter du pain")):
        store.ensure_list(REMINDER, name)
        store.create(REMINDER, name, ItemSpec(title))
    rep = SyncReport()
    _read_inbox(session, store, rep)
    assert rep.inbox_new == 1  # only "acheter du pain"
