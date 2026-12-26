"""A button leaves you on the page you pressed it from (same query string), never on the Desk by surprise."""

from __future__ import annotations

import re
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from planner.db import session_scope
from planner.models import Block, EmailItem, Task
from planner.web import auth
from planner.web.deps import safe_next
from planner.web.routes import checkin as checkin_routes

from tests.test_web import LOCAL, client, demo_db  # noqa: F401  (fixtures)

HOST = "http://localhost"


def post(client, url, data=None, current="", referer=""):  # noqa: F811
    """Press a button; returns where the app sends the browser."""
    headers = {}
    if current:
        headers |= {"HX-Request": "true", "HX-Boosted": "true", "HX-Current-URL": HOST + current}
    if referer:
        headers["Referer"] = HOST + referer
    r = client.post(url, data=data or {}, headers=headers, follow_redirects=False)
    assert r.status_code == 303, r.text[:300]
    return r.headers["location"]


@pytest.fixture()
def ids(demo_db):  # noqa: F811
    with session_scope(demo_db) as s:
        mail = EmailItem(message_id="<stay@test>", subject="Hello", sender="a@b.fr", account="INSA", triage="action")
        s.add(mail)
        s.flush()
        return SimpleNamespace(task=s.scalars(select(Task.id)).first(), block=s.scalars(select(Block.id)).first(), mail=mail.id)


# ------------------------------------------------------------ where "back" points
def test_htmx_url_wins_over_referer(client):  # noqa: F811
    assert post(client, "/mode", current="/week?ws=2026-11-30", referer="/tasks") == "/week?ws=2026-11-30"


def test_referer_when_no_htmx(client):  # noqa: F811
    assert post(client, "/mode", referer="/settings?tab=gym") == "/settings?tab=gym"


@pytest.mark.parametrize("url, section", [
    ("/capture", "/tasks"), ("/inbox/reminder/999999", "/inbox"), ("/memory/999999/keep", "/memory"),
    ("/secretary/999999/undo", "/secretary"), ("/jobs/offer/999999/hide", "/jobs"),
])
def test_no_header_falls_back_to_the_section(client, url, section):  # noqa: F811
    assert post(client, url, {"back": section}) == section


@pytest.mark.parametrize("url", ["/mode", "/theme", "/capture", "/jobs/offer/999999/hide", "/inbox/999999/newsletter",
                                 "/week/generate", "/week/approve"])
@pytest.mark.parametrize("evil", ["https://evil.example/tasks", "//evil.example/x", "http://localhost//evil.example",
                                  "http://localhost.evil.example/", "javascript:alert(1)", "http://[bad"])
def test_never_leaves_the_app(client, url, evil):  # noqa: F811
    r = client.post(url, data={"back": evil}, headers={"HX-Current-URL": evil, "Referer": evil}, follow_redirects=False)
    to = r.headers["location"]
    assert r.status_code == 303 and to.startswith("/") and not to.startswith("//") and "evil" not in to


@pytest.mark.parametrize("evil", ["/\t/evil.example", "/\n/evil.example", "//evil.example", "/\\evil.example"])
def test_safe_next_refuses_what_a_browser_reads_as_another_site(evil):
    assert safe_next(evil, "/week") == "/week"


def test_offsite_htmx_url_is_ignored_but_referer_still_counts(client):  # noqa: F811
    r = client.post("/mode", headers={"HX-Current-URL": "https://evil.example/tasks", "Referer": HOST + "/exams"},
                    follow_redirects=False)
    assert r.headers["location"] == "/exams"


def test_never_back_to_login_or_a_post_only_url(client):  # noqa: F811
    assert post(client, "/mode", current="/login?next=/week") == "/"
    assert post(client, "/mode", current="/week/edit") == "/week"  # shown by a POST: its section instead
    assert client.get("/week").status_code == 200


# ------------------------------------------------------------ the actions themselves
@pytest.mark.parametrize("url, data, page", [
    ("/capture", {"text": "Buy milk", "back": "/tasks"}, "/tasks?show=all&auto=1"),
    ("/capture", {"text": "", "back": "/"}, "/tasks?show=all&auto=1"),
    ("/tasks/add", {"title": "Read"}, "/tasks?show=all&auto=1"),
    ("/tasks/add", {}, "/tasks?show=all&auto=1"),
    ("/tasks/{task}", {"title": "Same", "status": "open"}, "/tasks/{task}"),
    ("/tasks/{task}", {"title": "Same", "status": "dropped"}, "/tasks/{task}"),
    ("/blocks/{block}/not-today", {"reason": "tired"}, "/blocks/{block}"),
    ("/inbox/email/{mail}", {"action": "zzz"}, "/inbox?all=1"),
    ("/inbox/email/{mail}/restore", {}, "/inbox?all=1"),
    ("/inbox/email/refresh", {}, "/inbox?all=1"),
    ("/inbox/reminder/999999", {"action": "ignore"}, "/inbox?all=1"),
    ("/pipeline/waiting/add", {"who": "Prof", "what": "DM"}, "/inbox/email/{mail}/draft"),
    ("/pipeline/waiting/999999/done", {}, "/"),
    ("/jobs/999999/save", {}, "/jobs?search=3"),
    ("/jobs/offer/999999/star", {}, "/jobs?search=3"),
    ("/jobs/search", {"title": ""}, "/jobs?search=3"),
    ("/week/template", {"template": "x", "ws": "2026-11-30"}, "/week?ws=2026-11-30"),
    ("/settings/gym", {}, "/settings?tab=gym"),
    ("/mode", {}, "/settings?tab=gym"),
    ("/theme", {"theme": "light"}, "/week?ws=2026-11-30"),
])
def test_action_stays_on_its_page(client, ids, url, data, page):  # noqa: F811
    page = page.format(**vars(ids))
    assert post(client, url.format(**vars(ids)), data, current=page) == page
    assert client.get(page).status_code == 200  # still there after the action


def test_crunch_feed_keeps_the_open_crunch_and_its_anchor(client):  # noqa: F811
    assert post(client, "/crunch/feed", {"name": "x", "on": "1"}, current="/crunch?kind=weekly&id=4") == \
        "/crunch?kind=weekly&id=4#sources"
    assert post(client, "/crunch/feed", {"name": "x", "on": "1"}) == "/crunch#sources"


def test_block_removed_from_its_own_page_goes_to_the_week(client, ids):  # noqa: F811
    assert post(client, f"/blocks/{ids.block}/drop", {"back": "/week"}, current=f"/blocks/{ids.block}") == "/week"


def test_bad_back_field_falls_back_to_the_week(client, ids):  # noqa: F811
    assert post(client, f"/blocks/{ids.block}/accept", {"back": "https://evil.example"}) == "/week"


# ------------------------------------------------------------ flows
def test_replan_ends_on_the_checkin(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(checkin_routes, "fingerprint", lambda p: "same")
    assert post(client, "/checkin/replan", {"fp": "same", "day": "2026-11-30"}, current="/checkin/replan?day=2026-11-30") \
        == "/checkin?day=2026-11-30"
    assert post(client, "/checkin/replan", {"fp": "same"}, current="/checkin/replan") == "/checkin"
    assert post(client, "/checkin/replan", {"fp": "old"}, current="/checkin/replan").startswith("/checkin/replan")


@pytest.mark.parametrize("start, end", [("/today", "/today"), ("/", "/"), ("", "/today")])
def test_overwhelmed_ends_where_it_started(client, start, end):  # noqa: F811
    html = client.get("/overwhelmed", headers={"HX-Current-URL": HOST + start} if start else {}).text
    fields = dict(re.findall(r'name="(keep|fp|back)" value="([^"]*)"', html))
    if "fp" not in fields:
        pytest.skip("no open block left today in the demo data")
    # through "Update preview", then "Do it"
    html = client.get("/overwhelmed", params={"picked": "1", "back": fields["back"]},
                      headers={"HX-Current-URL": HOST + "/overwhelmed"}).text
    fields = dict(re.findall(r'name="(keep|fp|back)" value="([^"]*)"', html))
    assert fields["back"] == end
    assert post(client, "/overwhelmed", fields, current="/overwhelmed?picked=1") == end
    assert f'href="{end}">Not now' in html


def test_review_steps_still_go_forward(client):  # noqa: F811
    ws = "2026-11-30"
    assert post(client, "/review/reflection", {"ws": ws}, current=f"/review?ws={ws}&step=1") == f"/review?ws={ws}&step=2"
    to = f"/review?ws={ws}&step=5"
    assert post(client, "/week/generate", {"ws": ws, "back": to}, current=to) == to


# ------------------------------------------------------------ session ended
def test_login_returns_to_the_page_not_the_desk(demo_db, monkeypatch):  # noqa: F811
    from planner.web.app import create_app

    monkeypatch.setattr(auth, "login_needed", lambda: True)
    c = TestClient(create_app(), base_url=HOST, client=LOCAL, follow_redirects=False)
    hx = {"HX-Request": "true", "HX-Current-URL": HOST + "/week?ws=2026-11-30"}
    assert c.post("/tasks/add", headers=hx).headers["hx-redirect"] == "/login?next=/week?ws=2026-11-30"
    assert c.get("/exams", headers=hx).headers["hx-redirect"] == "/login?next=/exams"
    # a POST address is not a page: never the `next` of a login
    assert c.post("/tasks/add", headers={"Referer": HOST + "/tasks?show=all&auto=1"}).headers["location"] == \
        "/login?next=/tasks?show=all%26auto=1"
    # an "&" inside a value survives the round trip
    to = c.get("/tasks?q=a%26b").headers["location"]
    assert parse_qs(urlparse(to).query)["next"] == ["/tasks?q=a%26b"]


# ------------------------------------------------------------ scroll (behaviour checked in a browser; wiring here)
def test_scroll_wiring(client):  # noqa: F811
    html = client.get("/tasks").text
    assert '"scrollIntoViewOnBoost": false' in html  # else htmx itself jumps to the top after every action
    assert "htmx:beforeSwap" in html and "window.atlasScroll" in html
