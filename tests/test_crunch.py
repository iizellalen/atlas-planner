"""Markets crunch: RSS parsing + dedupe, input budget, fake `claude` (ok / failure → headlines), schedule +
shared lock, rate limit, page, CLI, morning teaser. No internet: feeds come from a fake `get`."""

from __future__ import annotations

from datetime import date, time, timedelta

import pytest

from planner import config, settings
from planner.db import session_scope
from planner.ingest import rss
from planner.models import Crunch, EmailItem
from planner.terminal import brief, crunch
from planner.timeutil import local_dt
from tests.test_newsletters import BEEHIIV, INSA, SUBSTACK, mk, store
from tests.test_think import _fake, _result

SUN, TUE = date(2026, 12, 6), date(2026, 12, 8)
RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Stocks rally on Fed hopes</title><link>https://example.com/rally</link>
  <description>&lt;p&gt;S&amp;P 500 up 1.2%&lt;/p&gt;</description><pubDate>Tue, 08 Dec 2026 05:00:00 GMT</pubDate></item>
<item><title>Stocks rally on Fed hopes!</title><link>https://other.com/copy</link><pubDate>Tue, 08 Dec 2026 05:10:00 GMT</pubDate></item>
<item><title>Old news</title><link>https://example.com/old</link><pubDate>Mon, 01 Dec 2026 05:00:00 GMT</pubDate></item>
</channel></rss>"""
ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Carry trades unwind</title>
<link rel="alternate" href="https://quant.blog/carry"/><updated>2026-12-08T04:00:00Z</updated><summary>FX carry</summary></entry></feed>"""
RDF = b"""<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/">
<item><title>Rough volatility</title><link>https://arxiv.org/abs/1</link><description>Paper</description></item></rdf:RDF>"""
MD = """## 5 key moves
- **S&P 500** +1.2% — [Fed hopes](https://example.com/rally)
- Bund yields lower — ECB talk
## 1 concept to learn
Carry <script>alert(1)</script>"""


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")


def at(d, hhmm):
    h, m = hhmm.split(":")
    return local_dt(d, time(int(h), int(m)))


def fake_get(url):
    return RSS if "cnbc" in url else (ATOM if "alphaarchitect" in url else RDF)


def test_rss_parse_all_formats_and_dedupe():
    items = rss.parse(RSS, "CNBC") + rss.parse(ATOM, "Blog") + rss.parse(RDF, "arXiv")
    assert [i["link"] for i in items][-2:] == ["https://quant.blog/carry", "https://arxiv.org/abs/1"]
    assert items[0]["summary"] == "S&P 500 up 1.2%" and items[0]["published"].year == 2026
    titles = [i["title"] for i in rss.dedupe(items + rss.parse(RSS, "CNBC again"))]
    assert titles.count("Stocks rally on Fed hopes") == 1 and "Stocks rally on Fed hopes!" not in titles


def test_bad_feed_never_breaks_the_run():
    def get(url):
        if "bad" in url:
            raise TimeoutError("slow")
        return RSS
    items, status = rss.fetch_all([{"name": "Bad", "url": "https://bad"}, {"name": "Ok", "url": "https://ok"}], get=get)
    assert status["Bad"]["ok"] is False and "slow" in status["Bad"]["error"] and status["Ok"]["n"] == 3 and items


def test_detector_markets_words(session):
    got = store(session, mk("Morning Brew <x@morningbrew.com>", "ECB decision and CPI preview", "<m1@x>",
                            {"List-Unsubscribe": "<x>"}), BEEHIIV, SUBSTACK, INSA)
    assert got["<m1@x>"].category == "trading" and got["<nl2@x>"].category == "trading"
    assert got["<nl1@x>"].category == "tech" and got["<insa1@x>"].triage != "newsletter"


def test_input_has_markets_only_and_fits_budget(session):
    store(session, BEEHIIV, SUBSTACK, INSA)
    for e in session.query(EmailItem):
        e.created_at = at(TUE, "05:00")
    settings.set_(session, "markets_budget_kb", 1)
    text, used, rss_items = crunch.build_input(session, "daily", TUE, at(TUE, "06:45"), get=fake_get)
    assert "Stocks rally" in text and "OpenAI ships" not in text and "DS de maths" not in text
    assert len(text) <= 1000 and "Old news" not in text
    assert len(used["mail"]) == 1 and all(it["link"] in used["rss"] for it in rss_items)
    assert settings.get_kv(session, crunch.STATUS_KEY)["CNBC Markets"]["ok"] is True


def test_run_ok_no_tools_and_lock_released(db_path, tmp_path, monkeypatch):
    log = tmp_path / "args"
    with session_scope(db_path) as s:
        store(s, BEEHIIV)
    _fake(tmp_path, monkeypatch, f'for a in "$@"; do echo "[$a]" >> {log}; done; cat > {tmp_path}/stdin; '
                                 + _result(MD).replace("cat > /dev/null; ", ""))
    cid = crunch.execute("daily", target=str(db_path), now_dt=at(TUE, "06:46"), get=fake_get)
    with session_scope(db_path) as s:
        c = s.get(Crunch, cid)
        assert (c.status, c.runner) == ("ok", "claude") and "S&P 500" in c.markdown and c.items["mail"]
        assert not settings.get_kv(s, brief.LOCK_KEY)
    args, stdin = log.read_text(), (tmp_path / "stdin").read_text()
    assert "[--tools]\n[]\n" in args and "--allowedTools" not in args and "WebSearch" not in args and "dangerously" not in args
    assert "Stocks rally" in stdin and "Never invent a number" in stdin


def test_claude_fails_gives_headlines(db_path, tmp_path, monkeypatch):
    monkeypatch.setattr(crunch, "TIMEOUT_S", 1)
    _fake(tmp_path, monkeypatch, "sleep 5")
    cid = crunch.execute("daily", target=str(db_path), now_dt=at(TUE, "06:46"), get=fake_get)
    with session_scope(db_path) as s:
        c = s.get(Crunch, cid)
        assert c.runner == "rules" and "Claude was unavailable" in c.markdown
        assert "[Stocks rally on Fed hopes](https://example.com/rally)" in c.markdown


def test_schedule_catch_up_once_and_shared_lock(session):
    assert crunch.maybe_crunch(session, at(TUE, "06:44")) is None
    assert crunch.maybe_crunch(session, at(TUE, "09:30")) == "daily"  # Mac slept: caught up
    assert brief.maybe_brief(session, at(TUE, "09:31")) is None  # one claude run at a time
    session.add(Crunch(kind="daily", for_date=TUE, status="ok"))
    settings.set_kv(session, brief.LOCK_KEY, None)
    assert crunch.maybe_crunch(session, at(TUE, "09:35")) is None  # ran once
    assert crunch.maybe_crunch(session, at(SUN, "18:00")) == "weekly"


def test_rerun_rate_limited(db_path):
    from planner.timeutil import now

    with session_scope(db_path) as s:
        s.add(Crunch(kind="daily", for_date=TUE, status="ok", created_at=now() - timedelta(minutes=3)))
    assert "10 minutes" in crunch.start_now("daily", target=str(db_path))


def test_markdown_render_and_teaser():
    html = str(crunch.to_html(MD))
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert '<a href="https://example.com/rally"' in html and "<b>S&amp;P 500</b>" in html and "<h2>" in html
    assert crunch.teaser(MD) == "S&P 500 +1.2% — Fed hopes"


def test_page_cli_and_morning_line(db_path):
    from planner.jobs import messages
    from tests.test_review_fixes import client as make_client
    from tests.test_review_fixes import run

    with session_scope(db_path) as s:
        s.add(Crunch(kind="daily", for_date=TUE, status="ok", runner="claude", markdown=MD))
        s.add(Crunch(kind="weekly", for_date=SUN, status="ok", runner="rules", markdown="> Claude was unavailable"))
        store(s, BEEHIIV)
    client = make_client()
    page = client.get("/crunch").text
    assert "Bund yields lower" in page and "Markets Daily" in page and "CNBC Markets" in page
    assert "headlines only" in client.get("/crunch?kind=weekly").text
    assert "Newsletters (1)" in client.get("/inbox").text
    assert client.post("/crunch/feed", data={"name": "CNBC Markets", "on": "0"}).status_code in (200, 303)
    assert run(db_path, "crunch", "show")[1]["crunch"]["markdown"] == MD
    assert [c["kind"] for c in run(db_path, "crunch", "list")[1]["crunches"]] == ["daily", "weekly"]
    with session_scope(db_path) as s:
        assert settings.get(s, "markets_feeds_off") == ["CNBC Markets"]
        lines = messages.morning_content(s, at(TUE, "07:30"))
    assert any(line.startswith("📈 Markets: S&P 500 +1.2%") and "/crunch" in line for line in lines)
