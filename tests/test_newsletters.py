"""Newsletter detection, storage and hiding. Fake IMAP only: no internet, no real account."""

from __future__ import annotations

from datetime import timedelta
from email.message import EmailMessage

from planner.ingest.email_imap import fetch_recent, parse_message
from planner.models import EmailItem
from planner.services import emails, feed, mailstore
from planner.timeutil import now, today
from tests.test_mail_all import Box


def mk(sender, subject, mid, headers=None, body="Hello") -> bytes:
    m = EmailMessage()
    m["From"], m["Subject"], m["Message-ID"], m["Date"] = sender, subject, mid, "Sat, 28 Nov 2026 10:00:00 +0100"
    for k, v in (headers or {}).items():
        m[k] = v
    m.set_content(body)
    return m.as_bytes()


SUBSTACK = mk("TLDR AI <dan@tldrnewsletter.com>", "OpenAI ships a new model", "<nl1@x>",
              {"List-Unsubscribe": "<mailto:u@x>", "X-Mailer": "Substack"}, body="x" * 80_000)
BEEHIIV = mk("Markets Daily <hi@mail.beehiiv.com>", "Stocks rally", "<nl2@x>", {"X-Mailer": "beehiiv"})
INSA = mk("Scolarite <scol@insa-lyon.fr>", "DS de maths jeudi", "<insa1@x>", {"List-Id": "<etudiants.insa-lyon.fr>"})
FRIEND = mk("Ami <ami@example.com>", "weekly meeting?", "<f1@x>")


def store(s, *raws, account="Perso"):
    emails.process(s, [parse_message(r) for r in raws], account=account, cfg={"allow": ["*"], "keywords": [], "passes": ["triage"]})
    s.flush()
    return {e.message_id: e for e in s.query(EmailItem)}


def test_detection_from_headers(session):
    got = store(session, SUBSTACK, BEEHIIV, INSA, FRIEND)
    assert (got["<nl1@x>"].triage, got["<nl1@x>"].category) == ("newsletter", "tech")
    assert (got["<nl2@x>"].triage, got["<nl2@x>"].category) == ("newsletter", "trading")
    assert got["<insa1@x>"].triage != "newsletter" and got["<f1@x>"].triage != "newsletter"
    assert len(got["<nl1@x>"].body) <= 50_500  # full text, capped


def test_hidden_from_mail_desk_and_feed(session):
    got = store(session, SUBSTACK, FRIEND)
    inbox_ids = {e.id for e in emails.inbox(session, got["<f1@x>"].received_at)}
    assert got["<nl1@x>"].id not in inbox_ids and got["<f1@x>"].id in inbox_ids
    rows = feed._mails(session, now() - timedelta(days=30), full=False)
    assert all(r["id"] != got["<nl1@x>"].id for r in rows)


def test_sender_override_both_ways(session):
    got = store(session, SUBSTACK, FRIEND)
    e = mailstore.set_newsletter(session, got["<nl1@x>"].id, "not")
    assert e.triage != "newsletter" and e.status == "new"
    f = mailstore.set_newsletter(session, got["<f1@x>"].id, "auto")
    assert f.triage == "newsletter"
    again = store(session, mk("TLDR AI <dan@tldrnewsletter.com>", "Next issue", "<nl9@x>", {"List-Unsubscribe": "<x>"}),
                  mk("Ami <ami@example.com>", "hi", "<f9@x>"))
    assert again["<nl9@x>"].triage != "newsletter"  # remembered: not a newsletter
    assert again["<f9@x>"].triage == "newsletter"  # remembered: is one


def test_read_newsletters_collected_once_across_accounts(session):
    box = Box([SUBSTACK, BEEHIIV], seen={1, 2})  # already opened on the phone
    mails, _ = fetch_recent("h", "u", "p", "INBOX", today() - timedelta(days=2), lambda mid: False, connect=box)
    emails.process(session, mails, account="INSA")
    emails.process(session, mails, account="Perso")  # the same mails in a second mailbox
    assert session.query(EmailItem).filter(EmailItem.triage == "newsletter").count() == 2


def test_text_kept_30_days_for_newsletters(session):
    got = store(session, SUBSTACK, FRIEND)
    mailstore.wipe_text(session, before=now() + timedelta(minutes=1))
    session.flush(); session.expire_all()
    assert got["<nl1@x>"].body and not got["<f1@x>"].body
    mailstore.wipe_text(session, before=now() + timedelta(days=31))
    session.flush(); session.expire_all()
    assert not got["<nl1@x>"].body and got["<nl1@x>"].subject


def test_old_mails_leave_the_inbox(session):
    from datetime import UTC, datetime

    from planner.models import EmailItem

    t = datetime(2026, 12, 9, 12, tzinfo=UTC)
    mk = lambda mid, triage, days, deadline=None: EmailItem(  # noqa: E731
        message_id=mid, account="INSA", sender="a@insa-lyon.fr", subject=mid, triage=triage, status="new",
        received_at=t - timedelta(days=days), deadline=deadline)
    session.add_all([mk("info-new", "info", 3), mk("info-old", "info", 8), mk("act-new", "action", 10),
                     mk("act-old", "action", 15), mk("dl-later", "deadline", 30, t + timedelta(days=2)),
                     mk("dl-past", "deadline", 5, t - timedelta(days=3))])
    session.flush()
    assert {e.subject for e in emails.inbox(session, t)} == {"info-new", "act-new", "dl-later"}
    assert session.query(EmailItem).filter_by(subject="info-old").one().status == "new"  # hidden, not deleted


def test_inbox_newest_first(session):
    from datetime import UTC, datetime

    t = datetime(2026, 12, 9, 12, tzinfo=UTC)
    for mid, h in (("old", 5), ("newest", 1), ("mid", 3)):
        session.add(EmailItem(message_id=mid, account="INSA", sender="a@insa-lyon.fr", subject=mid, triage="info",
                              status="new", received_at=t - timedelta(hours=h)))
    session.flush()
    assert [e.subject for e in emails.inbox(session, t)] == ["newest", "mid", "old"]


def test_unsubscribe_link_alone_is_not_a_newsletter(session):
    prolific = mk("The Prolific Team <do-not-reply@prolific.com>", "Be a verified French speaker", "<p1@x>",
                  {"List-Unsubscribe": "<mailto:u@x>", "Return-Path": "<bounce@sendgrid.net>"})
    alert = mk("Trackr <hi@trackr.com>", "New spring week jobs", "<t1@x>", {"List-Unsubscribe": "<mailto:u@x>"})
    got = store(session, prolific, alert)
    assert got["<p1@x>"].triage != "newsletter" and got["<p1@x>"].id in {e.id for e in emails.inbox(session, got["<p1@x>"].received_at)}
    assert (got["<t1@x>"].triage, got["<t1@x>"].category) == ("newsletter", "jobs")


def test_put_back_in_inbox(session):
    got = store(session, SUBSTACK, FRIEND)
    f, nl = got["<f1@x>"], got["<nl1@x>"]
    emails.ignore(session, f.id)
    assert f.id not in {e.id for e in emails.inbox(session)}
    emails.restore(session, f.id)
    emails.restore(session, nl.id)
    ids = {e.id for e in emails.inbox(session)}
    assert {f.id, nl.id} <= ids and nl.triage != "newsletter"
