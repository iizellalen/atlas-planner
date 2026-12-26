"""Daily quant rep: one 5-minute question a day, misses come back (offline: engine/quant_bank.py computes everything).

One row per question. Its id is YYYYMMDD + a digit (0 = the day's question, 1-4 = "one more"), so two requests that
create today's question at the same moment can't make two of them: the second insert fails and reads the first.
A miss goes in box 1; each right answer moves it on (back after 3, 7, 21 days), then it retires. What is due and the
level of each topic are worked out from the answered rows, nothing else is stored.
"""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from planner import settings
from planner.engine import quant_bank as bank
from planner.models import QuantRep
from planner.timeutil import fmt_day, local_date, now, today, week_start

MAX_EXTRA = 4
DAYS = {1: 1, 2: 3, 3: 7, 4: 21}  # box -> back after this many days (box 5 = retired)
RETIRED = 5
UP_AFTER, DOWN_AFTER = 3, 2  # right first tries in a row / misses in a row
CANT_READ = "I can't read “{}” as a number. Try 3/8, 0.375 or 37.5%. It didn't count as an answer."


def execute(row_id: int, target=None) -> None:
    """No Claude job here: the bank computes its own answers (planner.terminal.ask expects this function)."""


def _slot(rep: QuantRep) -> int:
    return rep.id % 10


def _rep_id(day: date, slot: int) -> int:
    return int(day.strftime("%Y%m%d")) * 10 + slot


def reps_of(s: Session, day: date) -> list[QuantRep]:
    return list(s.scalars(select(QuantRep).where(QuantRep.for_date == day).order_by(QuantRep.id)))


def _answered(s: Session) -> list[QuantRep]:
    return list(s.scalars(select(QuantRep).where(QuantRep.correct.is_not(None)).order_by(QuantRep.id)))


# ---------------------------------------------------------------- spaced repetition, levels
def coming_back(answered: list[QuantRep]) -> list[QuantRep]:
    """The last answer of every question still in rotation, soonest first."""
    last = {r.key: r for r in answered}
    return sorted((r for r in last.values() if r.due_on and bank.title(r.key) != r.key), key=lambda r: (r.due_on, r.id))


def levels(answered: list[QuantRep]) -> dict[str, int]:
    """Topic -> level 1-3: up after 3 right first tries in a row, down after 2 misses in a row."""
    level, right, miss = dict.fromkeys(bank.TOPICS, 1), {}, {}
    for r in answered:
        t = r.topic
        if t not in level:
            continue
        if not r.correct:
            right[t], miss[t] = 0, miss.get(t, 0) + 1
            if miss[t] == DOWN_AFTER:
                level[t], miss[t] = max(1, level[t] - 1), 0
        else:
            miss[t] = 0
            right[t] = right.get(t, 0) + (r.box == 0)  # box 0 = right the first time; a miss that came back is not
            if right[t] == UP_AFTER:
                level[t], right[t] = min(max(bank.LEVELS), level[t] + 1), 0
    return level


def _pick(s: Session, day: date, slot: int) -> str:
    """The key to ask: a due miss first, else a new question from the topic asked longest ago."""
    answered = _answered(s)
    back = coming_back(answered)
    if back and back[0].due_on <= day:
        return back[0].key
    asked = {}  # topic or generator -> last time (row id)
    for r in s.scalars(select(QuantRep).order_by(QuantRep.id)):
        asked[r.topic] = asked[r.key.partition(":")[0]] = r.id
    busy, level = {r.key for r in back}, levels(answered)
    rng = random.Random(f"{day}|{slot}")
    for topic in sorted(bank.TOPICS, key=lambda t: asked.get(t, 0)):
        free = [k for k in bank.keys(topic, level[topic]) if k not in busy]
        if free:
            rng.shuffle(free)
            return min(free, key=lambda k: asked.get(k.partition(":")[0], 0))
    return rng.choice([k for t in bank.TOPICS for k in bank.keys(t, 1)])  # every question is in rotation


def _create(s: Session, day: date, slot: int) -> QuantRep:
    key = _pick(s, day, slot)
    last = s.scalars(select(QuantRep.question).where(QuantRep.key == key).order_by(QuantRep.id.desc())).first()
    for n in range(20):  # a returning question gets other numbers than last time
        q = bank.make(key, f"{day}|{key}" + (f"|{n}" if n else ""))
        if q.question != last:
            break
    rep = QuantRep(id=_rep_id(day, slot), for_date=day, key=key, topic=bank.GENS[key.partition(":")[0]].topic,
                   question=q.question, answer=q.answer, explanation=q.explanation)
    try:
        with s.begin_nested():
            s.add(rep)
    except IntegrityError:  # another request made it first
        return s.get(QuantRep, _rep_id(day, slot))
    return rep


# ---------------------------------------------------------------- the day
def current(s: Session, day: date | None = None) -> QuantRep:
    """The last question of the day (today's one is created on first view)."""
    day = day or today()
    reps = reps_of(s, day)
    return reps[-1] if reps else _create(s, day, 0)


def extras_left(rep: QuantRep) -> int:
    return MAX_EXTRA - _slot(rep)


def one_more(s: Session, day: date | None = None) -> QuantRep:
    """The next question of the day; the open one if it isn't answered yet."""
    day = day or today()
    rep = current(s, day)
    if rep.correct is None:
        return rep
    if extras_left(rep) <= 0:
        raise ValueError(f"That's {MAX_EXTRA + 1} questions today, enough. A new one comes tomorrow.")
    return _create(s, day, _slot(rep) + 1)


def answer(s: Session, rep_id: int, given: str, show: bool = False, now_dt: datetime | None = None) -> QuantRep:
    """Mark one question. show=True ("Show me") is a miss. An unreadable answer raises ValueError and doesn't count."""
    rep = s.get(QuantRep, rep_id)
    if rep is None:
        raise ValueError(f"no quant question {rep_id}")
    if rep.correct is not None:
        return rep  # a double click: the first answer stays
    now_dt = now_dt or now()
    given = " ".join(str(given or "").split())
    ok = False if show else bank.check(rep.answer, given)
    if ok is None:
        raise ValueError(CANT_READ.format(given[:40]))
    before = {r.key: r for r in _answered(s)}.get(rep.key)
    box = before.box if before is not None and before.due_on else 0
    box = 1 if not ok else min(box + 1, RETIRED) if box else 0
    due = local_date(now_dt) + timedelta(days=DAYS[box]) if box in DAYS else None
    # only if still open: two answers sent together count once
    s.execute(update(QuantRep).where(QuantRep.id == rep.id, QuantRep.correct.is_(None)).values(
        given="" if show else given[:200], correct=ok, box=box, due_on=due, answered_at=now_dt))
    s.refresh(rep)
    return rep


def switch(s: Session, on: bool) -> None:
    settings.set_(s, "quant_enabled", bool(on))


# ---------------------------------------------------------------- numbers for the page, the card and the CLI
def days_this_week(s: Session, day: date | None = None) -> int:
    """Days with at least one answer since Monday."""
    day = day or today()
    q = select(QuantRep.for_date).where(QuantRep.correct.is_not(None), QuantRep.for_date.between(week_start(day), day))
    return len(set(s.scalars(q)))


def back_text(rep: QuantRep, day: date | None = None) -> str:
    """When this question returns, in words ('' = it doesn't)."""
    if rep.due_on is None:
        return ""
    n = (rep.due_on - (day or today())).days
    return "today" if n <= 0 else "tomorrow" if n == 1 else f"{fmt_day(rep.due_on)} (in {n} days)"


def stats(s: Session, day: date | None = None) -> dict:
    day = day or today()
    answered = _answered(s)
    level = levels(answered)
    topics = []
    for t, name in bank.TOPICS.items():
        mine = [r for r in answered if r.topic == t]
        topics.append({"topic": name, "level": level[t],
                       "right": sum(bool(r.correct) for r in mine), "asked": len(mine)})
    return {"days_this_week": days_this_week(s, day), "answered": len(answered),
            "right": sum(bool(r.correct) for r in answered), "topics": topics,
            "coming_back": [{"title": bank.title(r.key), "topic": bank.TOPICS.get(r.topic, r.topic),
                             "due": r.due_on.isoformat(), "when": back_text(r, day)} for r in coming_back(answered)]}


def recent(s: Session, day: date | None = None, days: int = 14) -> list[QuantRep]:
    """Answered questions of the last 14 days, newest first."""
    day = day or today()
    return list(s.scalars(select(QuantRep).where(QuantRep.correct.is_not(None), QuantRep.for_date <= day,
                                                 QuantRep.for_date > day - timedelta(days=days))
                          .order_by(QuantRep.id.desc())))


def view(rep: QuantRep) -> dict:
    """One question for the CLI: the answer only once the user has answered."""
    out = {"id": rep.id, "date": rep.for_date.isoformat(), "topic": bank.TOPICS.get(rep.topic, rep.topic),
           "level": int(rep.key.partition(":")[2] or 1), "question": rep.question, "answered": rep.correct is not None}
    if rep.correct is not None:
        out |= {"given": rep.given or None, "correct": rep.correct, "answer": bank.pretty(rep.answer),
                "explanation": rep.explanation, "comes_back": rep.due_on.isoformat() if rep.due_on else None}
    return out
