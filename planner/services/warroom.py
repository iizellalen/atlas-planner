"""Exam war room: every coming exam on one page, one next step each, and past papers.

Pure rules first (next_step, stakes, start_reason, readiness), then the database part.
Topics the user types here are the user's own: kept and rated at once, never proposals.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import settings
from planner.models import Exam, PastPaper, Task, Topic
from planner.services import catalog, topics
from planner.services.actionlog import log
from planner.subjects import UNKNOWN_SUBJECT
from planner.timeutil import day_end, fmt_dt, fmt_minutes, local_date, now

MAX_TOPICS = 30
CARD_DAYS = 35  # the Desk card shows from this many days before an exam
PAPER_MIN = 120
START_MIN = 25  # "start now" on the revise step


# ---------------------------------------------------------------- pure rules
def next_step(n_topics: int, n_unrated: int, papers: list[tuple[str, bool]], weakest: str | None) -> tuple[str, str]:
    """The one next step (kind, text). `papers` = (title, done), oldest first."""
    if not n_topics:
        return "topics", "Type the topics (5 min)"
    if n_unrated:
        return "rate", f"Rate {n_unrated} topic{'s' if n_unrated > 1 else ''}, one tap each"
    if not papers:
        return "paper_add", "Add one past paper"
    todo = [title for title, done in papers if not done]
    if todo:
        return "paper_do", f"Do “{todo[0]}”"
    return "revise", f"Revise your weakest topic: {weakest}"


def coverage(confidences: list[int], papers_done: int, papers_total: int) -> float:
    """0 (nothing) … 1 (all topics at 5, all papers done). Only used to order exams, never shown."""
    t = sum(c - 1 for c in confidences) / (4 * len(confidences)) if confidences else 0.0
    p = papers_done / papers_total if papers_total else 0.0
    return (t + p) / 2


def stakes(coefficient: float, covered: float, days: int) -> float:
    """What is at stake: coefficient x low coverage x closeness (a well covered exam still counts a little)."""
    return (coefficient or 1) * max(1 - covered, 0.1) / max(days, 1)


def start_reason(coefficient: float, covered: float, days: int) -> str:
    cov = "nothing covered yet" if covered == 0 else "little covered" if covered < 0.5 else "partly covered"
    return f"coefficient {coefficient:g}, {cov}, {days_left(days)}"


def days_left(days: int) -> str:
    return "today" if days <= 0 else "tomorrow" if days == 1 else f"in {days} days"


def readiness(confidences: list[int], n_topics: int, papers_done: int, papers_total: int, minutes_done: int) -> str:
    """Only counts, no made-up percentage."""
    parts = [_n(n_topics, "topic")]
    if confidences:
        parts[0] += f" (average {sum(confidences) / len(confidences):.1f}/5)"
    parts.append(f"{papers_done} of {_n(papers_total, 'paper')} done" if papers_total else "0 papers")
    if minutes_done:
        parts.append(f"{fmt_minutes(minutes_done)} revised")
    state = "" if papers_done or minutes_done else ": no work done yet" if n_topics or papers_total else ": not started"
    return ", ".join(parts) + state


def _n(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# ---------------------------------------------------------------- reading
def subject_name(ex: Exam) -> str:
    return ex.subject if ex.subject and ex.subject != UNKNOWN_SUBJECT else ex.title or "Exam"


def _papers(s: Session, exam_id: int) -> list[PastPaper]:
    return list(s.scalars(select(PastPaper).where(PastPaper.exam_id == exam_id).order_by(PastPaper.id)))


def _paper_task(s: Session, paper_id: int) -> Task | None:
    q = select(Task).where(Task.source_ref == f"paper:{paper_id}", Task.status.in_(["open", "done"]))
    return s.scalars(q.order_by(Task.id.desc())).first()


def _start_task(tasks: list[Task], topic: Topic | None, now_dt: datetime) -> Task | None:
    """The open revision task "Start now" would work on: the weakest topic's one, else the most urgent."""
    open_ = [t for t in tasks if t.status == "open" and not (t.source_ref or "").startswith("paper:")
             and (t.not_before is None or t.not_before <= now_dt) and (t.deadline is None or t.deadline > now_dt)]
    return min(open_, default=None, key=lambda t: (topic is None or t.topic_id != topic.id,
                                                   t.deadline.timestamp() if t.deadline else float("inf"), t.id))


def _card(s: Session, ex: Exam, now_dt: datetime) -> dict:
    # Weekly, per-topic and paper revision tasks all carry exam_id
    tasks = list(s.scalars(select(Task).where(Task.exam_id == ex.id, Task.category == "revision")))
    blocks = [b for t in tasks for b in t.blocks]
    done = sum(b.actual_minutes or 0 for b in blocks if b.result in ("done", "half"))
    planned = sum(b.minutes for b in blocks if b.state == "approved" and not b.result and b.end > now_dt)
    tps = sorted((t for t in ex.topics if t.status != "rejected"), key=lambda t: t.id)
    rated = [t for t in tps if t.ready]
    weakest = min(rated, default=None, key=lambda t: (t.confidence, t.id))
    papers = _papers(s, ex.id)
    n_done = sum(1 for p in papers if p.done_at)
    confs = [t.confidence for t in rated]
    kind, text = next_step(len(tps), len(tps) - len(rated), [(p.title, bool(p.done_at)) for p in papers],
                           weakest.name if weakest else None)
    return dict(ex=ex, name=subject_name(ex), days=(local_date(ex.date) - local_date(now_dt)).days, topics=tps,
                minutes_done=done, minutes_planned=planned, papers=papers, papers_done=n_done,
                in_tasks={p.id for p in papers if _paper_task(s, p.id)}, step=kind, step_text=text,
                step_paper=next((p for p in papers if not p.done_at), None),
                start_task=_start_task(tasks, weakest, now_dt) if kind == "revise" else None,
                covered=coverage(confs, n_done, len(papers)),
                readiness=readiness(confs, len(tps), n_done, len(papers), done), start_here=False, reason="")


def overview(s: Session, now_dt: datetime | None = None) -> dict:
    """{"cards": in date order, "header": one line, "start": the "start here" card or None}."""
    now_dt = now_dt or now()
    q = select(Exam).where(Exam.status == "confirmed", Exam.date > now_dt).order_by(Exam.date, Exam.id)
    cards = [_card(s, ex, now_dt) for ex in s.scalars(q)]
    if not cards:
        return {"cards": [], "header": "", "start": None}
    start = max(cards, key=lambda c: stakes(c["ex"].coefficient, c["covered"], c["days"]))  # a tie: the first one
    start["start_here"] = True
    start["reason"] = start_reason(start["ex"].coefficient, start["covered"], start["days"])
    header = f"First exam {days_left(cards[0]['days'])}"
    if len(cards) > 1:
        span = cards[-1]["days"] - cards[0]["days"] + 1
        header += f" · {len(cards)} exams in {_n(span, 'day')}"
    return {"cards": cards, "header": header, "start": start}


def desk_card(s: Session, now_dt: datetime | None = None) -> dict | None:
    v = overview(s, now_dt)
    return v if v["cards"] and v["cards"][0]["days"] <= CARD_DAYS else None


def paper_json(p: PastPaper) -> dict:
    return {"id": p.id, "title": p.title, "link": p.link, "done": bool(p.done_at), "score": p.score}


def summary(s: Session, now_dt: datetime | None = None) -> dict:
    """For the CLI."""
    v = overview(s, now_dt)
    st = v["start"]
    return {
        "header": v["header"] or "No confirmed exam coming up.",
        "start_here": st and {"exam_id": st["ex"].id, "subject": st["name"], "why": st["reason"],
                             "next_step": st["step_text"]},
        "exams": [{"exam_id": c["ex"].id, "subject": c["name"], "title": c["ex"].title, "date": fmt_dt(c["ex"].date),
                   "days_left": c["days"], "coefficient": c["ex"].coefficient, "readiness": c["readiness"],
                   "next_step": c["step_text"], "minutes_done": c["minutes_done"],
                   "minutes_planned": c["minutes_planned"],
                   "topics": [{"id": t.id, "name": t.name, "confidence": t.confidence if t.ready else None}
                              for t in c["topics"]],
                   "papers": [paper_json(p) for p in c["papers"]]} for c in v["cards"]],
    }


# ---------------------------------------------------------------- writing (only on the user's click / command)
def _exam(s: Session, exam_id: int) -> Exam:
    ex = s.get(Exam, exam_id)
    if ex is None or ex.status != "confirmed":
        raise ValueError(f"No confirmed exam with id {exam_id}.")
    return ex


def _paper(s: Session, paper_id: int) -> PastPaper:
    p = s.get(PastPaper, paper_id)
    if p is None:
        raise ValueError(f"No past paper with id {paper_id}.")
    return p


def add_topics(s: Session, exam_id: int, text: str, confidence: int) -> tuple[int, int]:
    """One topic per line, all at `confidence`. Returns (added, left out because of the cap).
    A name found in a mail (or rejected before) that the user types themselves is kept; names already kept are skipped."""
    ex = _exam(s, exam_id)
    if not 1 <= confidence <= 5:
        raise ValueError("Confidence is 1 (never seen) to 5 (could teach it).")
    names = [n[:200] for n in (" ".join(line.split()).lstrip("-•* ") for line in text.splitlines()) if n]
    if not names:
        raise ValueError("Type at least one topic, one per line.")
    have = {t.name.casefold(): t for t in ex.topics}
    room = MAX_TOPICS - sum(1 for t in ex.topics if t.status != "rejected")
    added, left, new = 0, 0, []
    for name in names:
        t = have.get(name.casefold())
        if t is not None and t.status == "kept":
            continue
        if (t is None or t.status == "rejected") and room <= 0:
            left += 1
            continue
        if t is None:
            t = Topic(name=name, status="kept", rated=True, confidence=confidence, source="manual")
            ex.topics.append(t)
            have[name.casefold()] = t
            new.append(name)
            room -= 1
        else:
            room -= t.status == "rejected"
            topics.keep(s, t.id)
            topics.set_confidence(s, t.id, confidence)
        added += 1
    s.flush()
    if new:
        log(s, "topic_add", {"exam_id": ex.id, "names": new, "confidence": confidence})
    return added, left


def rate(s: Session, topic_id: int, confidence: int) -> Topic:
    """One tap 1–5. Rating a topic found in a mail also keeps it (as on the Exams page)."""
    t = topics.set_confidence(s, topic_id, confidence)
    if t.status == "proposed":
        topics.keep(s, topic_id)
    return t


def add_paper(s: Session, exam_id: int, title: str, link: str = "") -> PastPaper:
    ex = _exam(s, exam_id)
    title, link = " ".join(title.split()), (link or "").strip()
    if not 1 <= len(title) <= 200:
        raise ValueError("Give the past paper a title (1–200 characters).")
    if link:
        try:
            u = urlparse(link)
            ok = u.scheme in ("http", "https") and bool(u.hostname) and len(link) <= 800
        except ValueError:
            ok = False
        if not ok:
            raise ValueError("The link must start with http:// or https:// (or leave it empty).")
    if any(p.title.casefold() == title.casefold() for p in _papers(s, exam_id)):
        raise ValueError(f"“{title}” is already in the list.")
    p = PastPaper(exam_id=ex.id, title=title, link=link)
    s.add(p)
    s.flush()
    log(s, "paper_add", {"paper_id": p.id, "exam_id": ex.id, "title": title})
    return p


def parse_score(text: str | None) -> float | None:
    """'12,5' -> 12.5; empty -> None."""
    text = (text or "").strip().replace(",", ".")
    if not text:
        return None
    try:
        score = float(text)
    except ValueError:
        score = -1.0
    if not 0 <= score <= 20:
        raise ValueError("The score is out of 20 (0 to 20), or leave it empty.")
    return score


def paper_done(s: Session, paper_id: int, score: float | None = None, now_dt: datetime | None = None) -> PastPaper:
    p = _paper(s, paper_id)
    if score is not None and not 0 <= score <= 20:
        raise ValueError("The score is out of 20 (0 to 20), or leave it empty.")
    p.done_at = p.done_at or now_dt or now()
    if score is not None:
        p.score = score
    log(s, "paper_done", {"paper_id": p.id, "title": p.title, "score": p.score})
    return p


def paper_undo(s: Session, paper_id: int) -> PastPaper:
    p = _paper(s, paper_id)
    p.done_at = p.score = None
    log(s, "paper_undo", {"paper_id": p.id, "title": p.title})
    return p


def remove_paper(s: Session, paper_id: int) -> str:
    """Removes the paper from the list. A task made with "Plan it" stays in Tasks."""
    p = _paper(s, paper_id)
    title = p.title
    for t in s.scalars(select(Task).where(Task.source_ref == f"paper:{p.id}")):
        t.source_ref = ""  # SQLite can give the same id to a later paper
    log(s, "paper_remove", {"paper_id": p.id, "exam_id": p.exam_id, "title": title, "link": p.link, "score": p.score})
    s.delete(p)
    return title


def plan_paper(s: Session, paper_id: int, now_dt: datetime | None = None) -> tuple[Task, bool]:
    """A 2 h revision task, due the day before the exam: no block, the planner places it. (task, created now?)"""
    p = _paper(s, paper_id)
    if p.done_at:
        raise ValueError("This paper is already done.")
    if t := _paper_task(s, p.id):
        return t, False
    ex = _exam(s, p.exam_id)
    deadline = day_end(local_date(ex.date) - timedelta(days=1)) - timedelta(minutes=1)
    if deadline <= (now_dt or now()):
        raise ValueError("The exam is too close to plan a full paper.")
    low, subject = p.title.casefold(), subject_name(ex)
    title = p.title if low.startswith("annale") else (
        f"Annale {p.title}" if subject.casefold() in low else f"Annale {subject} {p.title}")
    t = catalog.add_task(s, title[:300], ex.subject, "revision", deadline, PAPER_MIN,
                         int(settings.get(s, "auto_task_priority")),
                         tiny_step="Open the paper and read exercise 1 (2 min).")
    t.exam_id, t.source_ref, t.notes = ex.id, f"paper:{p.id}", p.link
    return t, True
