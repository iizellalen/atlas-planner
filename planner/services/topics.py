"""Exam topics: verify (keep / rename / reject) and rate (confidence 1–5).

A topic is "ready" (gets revision sessions) only once it is kept AND rated.
Topics found in emails arrive as proposals; topics you type yourself are ready at once.
Every change is written to the action log.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner.models import Exam, Task, Topic
from planner.services.actionlog import log


def pending(s: Session) -> list[Topic]:
    """Topics still waiting for you: not rejected, and not yet kept + rated (ignored exams left out)."""
    q = select(Topic).join(Exam).where(Exam.status != "ignored", Topic.status != "rejected").order_by(Exam.date, Topic.id)
    return [t for t in s.scalars(q) if not t.ready]


def _get(s: Session, topic_id: int) -> Topic:
    t = s.get(Topic, topic_id)
    if t is None:
        raise ValueError(f"No topic with id {topic_id}.")
    return t


def keep(s: Session, topic_id: int) -> Topic:
    t = _get(s, topic_id)
    t.status = "kept"
    log(s, "topic_keep", {"topic_id": t.id, "name": t.name})
    return t


def reject(s: Session, topic_id: int) -> Topic:
    """Rejected topics lose their open revision sessions (nothing you did is deleted)."""
    t = _get(s, topic_id)
    t.status = "rejected"
    for task in s.scalars(select(Task).where(Task.topic_id == t.id, Task.status == "open")):
        task.status = "dropped"
    log(s, "topic_reject", {"topic_id": t.id, "name": t.name})
    return t


def rename(s: Session, topic_id: int, name: str) -> Topic:
    name = " ".join(name.split())
    if not 1 <= len(name) <= 200:
        raise ValueError("A topic name needs 1–200 characters.")
    t = _get(s, topic_id)
    log(s, "topic_rename", {"topic_id": t.id, "from": t.name, "to": name})
    t.name = name
    if t.status == "proposed":  # renaming means you keep it
        t.status = "kept"
    return t


def set_confidence(s: Session, topic_id: int, confidence: int) -> Topic:
    if not 1 <= int(confidence) <= 5:
        raise ValueError("Confidence is 1 (never seen) to 5 (could teach it).")
    t = _get(s, topic_id)
    if t.status == "rejected":
        raise ValueError("This topic was rejected: keep it first.")
    log(s, "topic_confidence", {"topic_id": t.id, "from": t.confidence if t.rated else None, "to": int(confidence)})
    t.confidence, t.rated = int(confidence), True
    return t


# ---------------------------------------------------------------- proposals (email / Moodle / Claude Code)
def propose(s: Session, exam_id: int, names: list[str], source: str) -> list[Topic]:
    """Add topics as proposals (unrated). Names the exam already has — even rejected ones — are skipped."""
    from planner.llm.features import _norm

    ex = s.get(Exam, exam_id)
    if ex is None:
        raise ValueError(f"No exam with id {exam_id}.")
    names = [" ".join(n.split()) for n in names]
    if len(names) > 20 or any(not 1 <= len(n) <= 200 for n in names):
        raise ValueError("Give 1–20 topic names of 1–200 characters.")
    have = {_norm(t.name) for t in ex.topics}
    new = []
    for n in names:
        if _norm(n) in have:
            continue
        have.add(_norm(n))
        t = Topic(name=n, status="proposed", rated=False, source=source)
        ex.topics.append(t)  # through the relationship, so ex.topics is up to date in this session
        new.append(t)
    s.flush()
    if new:
        log(s, "topic_proposed", {"exam_id": ex.id, "source": source, "names": [t.name for t in new]},
            actor="user" if source == "claude" else "secretary")
    return new


def exam_refs(s: Session):
    from planner.secretary.topics_extract import ExamRef

    return [ExamRef(e.id, e.subject, e.date) for e in s.scalars(select(Exam).where(Exam.status != "ignored"))]


def from_text(s: Session, subject_tag: str, subject_line: str, text: str, mentioned, source: str,
              use_llm: bool) -> tuple[int | None, list[Topic]]:
    """An email / Moodle item about an exam -> proposed topics for the matching exam."""
    from planner.secretary.classify import mentions_exam
    from planner.secretary.topics_extract import extract, match_exam
    from planner.timeutil import local_date, now

    if not mentions_exam(subject_line, text):
        return None, []
    exam_id = match_exam(exam_refs(s), subject_tag, local_date(mentioned) if mentioned else None, now())
    if exam_id is None:
        return None, []
    names, _ = extract(subject_line, text, use_llm)
    return exam_id, propose(s, exam_id, names, source) if names else []


def waiting_count(s: Session) -> int:
    return len(pending(s))
