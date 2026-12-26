"""Step 2: `atlas feed` and `atlas mail list|show`. Hidden mails never reach Claude."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from planner import cli, settings
from planner.models import Block, ChatMessage, EmailItem, EventChange, Task
from planner.services import feed, mailstore
from planner.timeutil import now


@pytest.fixture()
def s(session):
    return session


def mail(s, mid, subject, body="Le texte du mail.", sender="prof@insa-lyon.fr", account="INSA", can=True, ago_h=1):
    e = EmailItem(message_id=mid, account=account, sender=sender, subject=subject, body=body, triage="info",
                  received_at=now() - timedelta(hours=ago_h), created_at=now() - timedelta(hours=ago_h),
                  claude_can_read=can)
    s.add(e)
    s.flush()
    return e


def run(db_path, *argv):
    import contextlib
    import io

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cli.main(["--db", str(db_path), *argv])
    return code, json.loads(buf.getvalue())


def test_feed_groups_and_labels(s):
    since = now() - timedelta(days=1)
    mail(s, "<a>", "DS lundi", body="Le DS de maths est lundi 8h.")
    s.add(Task(title="Acheter cahier", category="admin", source="nextup", created_at=now() - timedelta(hours=2)))
    s.add(EventChange(change="cancelled", title="CM Physique", detected_at=now() - timedelta(hours=3)))
    s.add(ChatMessage(session_id="x", role="me", text="j'ai pas fait la séance de maths"))
    t = Task(title="DM Physique", category="homework", deadline=now() + timedelta(days=3), est_minutes=60,
             remaining_minutes=60, carry_count=1)
    s.add(t)
    s.flush()
    s.add(Block(task_id=t.id, start=now() - timedelta(hours=5), end=now() - timedelta(hours=4), state="approved",
                title="DM Physique", result="half", checked_in_at=now() - timedelta(hours=1)))
    s.flush()
    out = feed.build(s, since, now())
    assert out["mail"][0]["source"] == "mail" and out["mail"][0]["account"] == "INSA"
    assert "lundi 8h" in out["mail"][0]["body"] and out["mail"][0]["id"]
    assert [x["title"] for x in out["nextup"]] == ["Acheter cahier"]
    assert out["calendar_changes"][0]["change"] == "cancelled"
    assert out["checkins"][0]["result"] == "half" and out["checkins"][0]["carry_count"] == 1
    assert out["chat"][0]["text"] == "j'ai pas fait la séance de maths"
    assert any(d["title"] == "DM Physique" for d in out["deadlines_14d"])


def test_mail_show_refuses_hidden(s, db_path):
    a = mail(s, "<a>", "Visible")
    b = mail(s, "<b>", "Caché", can=False)
    s.commit()
    code, out = run(db_path, "mail", "show", str(a.id))
    assert code == 0 and out["mail"]["body"] == "Le texte du mail."
    code, out = run(db_path, "mail", "show", str(b.id))
    assert code == 1 and "can't read" in out["error"]


def test_hidden_later_disappears_everywhere(s, db_path):
    a = mail(s, "<a>", "Secret", sender="ami@x.fr", body="très privé")
    since = now() - timedelta(days=1)
    assert feed.build(s, since, now())["mail"]
    mailstore.block_sender(s, a.id)
    s.commit()
    out = feed.build(s, since, now())
    assert out["mail"] == [] and "très privé" not in json.dumps(out) and "Secret" not in json.dumps(out)
    assert out["more"].get("mail", 0) == 0
    code, res = run(db_path, "mail", "show", str(a.id))
    assert code == 1
    # a per-mail "yes" doesn't beat the sender never-list
    mailstore.set_claude_read(s, a.id, True)
    s.commit()
    assert feed.build(s, since, now())["mail"] == []


def test_feed_size_cap(s):
    for i in range(300):
        mail(s, f"<{i}>", f"Mail {i}", body="blabla " * 2000, ago_h=1 + i / 100)
    out = feed.build(s, now() - timedelta(days=7), now())
    assert len(json.dumps(out, ensure_ascii=False, default=str)) <= 50_000
    assert out["more"]["mail"] > 0 and len(out["mail"]) <= 40


def test_feed_since_last_think(s):
    assert feed.since_marker(s, "last-think", now()) <= now() - timedelta(hours=23)
    mark = now() - timedelta(hours=3)
    settings.set_kv(s, "think_last_at", mark.isoformat())
    assert feed.since_marker(s, "last-think", now()) == mark
    assert feed.since_marker(s, "7d", now()) <= now() - timedelta(days=7) + timedelta(seconds=1)
    mail(s, "<old>", "Old", ago_h=5)
    mail(s, "<new>", "New", ago_h=1)
    assert [m["subject"] for m in feed.build(s, mark, now())["mail"]] == ["New"]


def test_mail_list_has_no_body(s, db_path):
    mail(s, "<a>", "Visible", body="SECRET-BODY-1")
    mail(s, "<b>", "Perso", account="Perso", can=False, body="SECRET-BODY-2")
    s.commit()
    code, out = run(db_path, "mail", "list")
    assert code == 0 and "SECRET-BODY" not in json.dumps(out)
    assert {m["subject"]: m["claude_can_read"] for m in out["mails"]} == {"Visible": True, "Perso": False}
    code, out = run(db_path, "mail", "list", "--account", "insa")
    assert [m["subject"] for m in out["mails"]] == ["Visible"]


def test_feed_full_gives_whole_body(s, db_path):
    mail(s, "<a>", "Long", body="x" * 5000)
    s.commit()
    _, short = run(db_path, "feed", "--since", "24h")
    _, full = run(db_path, "feed", "--since", "24h", "--full")
    assert len(short["mail"][0]["body"]) <= 1300 and len(full["mail"][0]["body"]) == 5000


def test_exam_emails_never_extract_hidden_mail(s, db_path):
    e = mail(s, "<h>", "DS de physique", body="Le DS portera sur : HIDDEN-TOPIC", can=False)
    e.snippet = e.body
    s.commit()
    code, out = run(db_path, "exam-emails")
    assert code == 0 and "HIDDEN-TOPIC" not in json.dumps(out)


def test_long_chat_messages_never_push_out_the_mail(s):
    from planner.models import ChatMessage

    for i in range(10):
        mail(s, f"m{i}", f"Sujet {i}")
    for _ in range(3):
        s.add(ChatMessage(session_id="x", role="me", text="a" * 7000))
    s.flush()
    out = feed.build(s, now() - timedelta(hours=24), now(), limit_chars=8000)
    assert len(json.dumps(out, ensure_ascii=False, default=str)) <= 8000
    assert len(out["mail"]) == 10
