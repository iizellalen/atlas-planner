"""Codeforces, GitHub, Hevy and Anki: contests into the plan, "done" detected from real activity,
and an Anki review task when many cards are due.

Detection only PROPOSES "mark this block done" (Secretary page), unless you made it a
level-2 rule. The block must be over, not checked in yet, and from the last 2 days.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner import config, settings
from planner.engine.extras import activity_in_block
from planner.ingest import anki, codeforces, github, hevy
from planner.models import Block, Task
from planner.secretary import actions
from planner.services.planning import add_fixed_event

LOOKBACK = timedelta(days=2)
UPSOLVE_MIN = 60


def add_contest(s: Session, c: codeforces.Contest) -> Task:
    """The contest becomes a fixed event; an "Upsolve" task follows (within 3 days)."""
    end = c.start + timedelta(minutes=c.minutes)
    add_fixed_event(s, f"Codeforces: {c.name}", c.start, end)
    t = Task(title=f"Upsolve {c.name}", subject="Codeforces", category="project", base_priority=2,
             est_minutes=UPSOLVE_MIN, remaining_minutes=UPSOLVE_MIN, not_before=end, deadline=end + timedelta(days=3),
             source="codeforces", source_ref=f"cf:{c.id}", tiny_step="Open the first problem you didn't solve.")
    s.add(t)
    s.flush()
    return t


def is_cf_block(b: Block) -> bool:
    return "codeforces" in f"{b.title} {b.task.subject}".lower()


def _squash(x: str) -> str:
    return re.sub(r"[^a-z0-9]", "", x.lower())


def is_code_block(b: Block, repos: list[str]) -> bool:
    """A Project block, or a block (e.g. a side-project backlog slot "Car City") named like one of your repos
    ("car-city", "CarCity", "car_city" all match)."""
    title = _squash(b.title)
    return b.kind == "project" or any(_squash(r.split("/")[-1]) in title for r in repos if _squash(r.split("/")[-1]))


def detect_done(s: Session, now_dt: datetime, commits=github.commit_times, subs=codeforces.submission_times,
                workouts=hevy.workout_starts) -> list[str]:
    """Propose (or, level 2, do) "done" for blocks with a commit / submission / workout. Returns log lines."""
    repos = [r for r in settings.get(s, "github_repos") if "/" in r]
    handle = str(settings.get(s, "codeforces_handle")).strip()
    use_hevy = bool(settings.get(s, "hevy_enabled") and config.env("HEVY_API_KEY"))
    from planner.services import garmin

    use_garmin = bool(garmin.snapshot(s))
    if not repos and not handle and not use_hevy and not use_garmin:
        return []
    lo = now_dt - LOOKBACK
    q = select(Block).where(Block.state == "approved", Block.result.is_(None), Block.start >= lo, Block.end <= now_dt)
    # Blocks of course modules / exam topics are skipped: undoing their check-in wouldn't be exact.
    blocks = [b for b in s.scalars(q) if not (b.task.module_id or b.task.topic_id)]
    out: list[str] = []
    sources: list[tuple[str, list[datetime], Callable]] = []
    for repo in repos:
        try:
            sources.append((f"GitHub commit on {repo}", commits(repo, lo, now_dt), lambda b: is_code_block(b, repos)))
        except Exception as exc:  # GitHub down / rate-limited: try again next time
            out.append(f"github {repo} failed: {type(exc).__name__}")
    if handle:
        try:
            sources.append(("Codeforces submission", subs(handle, lo), is_cf_block))
        except Exception as exc:
            out.append(f"codeforces failed: {type(exc).__name__}")
    if use_hevy:
        try:
            sources.append(("Hevy workout", workouts(lo), lambda b: b.kind == "gym"))
        except Exception as exc:
            out.append(f"hevy failed: {type(exc).__name__}")
    if use_garmin:  # from the last read of garmin.db (no network)
        sources.append(("Garmin workout", garmin.workout_times(s, lo), lambda b: b.kind == "gym"))
    for b in blocks:
        for why, times, matches in sources:
            if matches(b) and activity_in_block(b.start, b.end, times):
                a = actions.act(s, "mark_done", f"“{b.title}” done? ({why})", {"block_id": b.id, "why": why},
                                key=f"mark_done:{b.id}")
                if a:
                    out.append(f"mark_done {b.title}: {a.status}")
                break
    return out


def anki_review(s: Session, now_dt: datetime, count=anki.due_count) -> list[str]:
    """Many cards due -> an "Anki reviews" task due tonight (through the secretary: logged, undoable)."""
    try:
        n = count()
    except Exception as exc:  # Anki closed / add-on missing: nothing to do
        return [f"anki unreachable: {type(exc).__name__}"]
    if n < int(settings.get(s, "anki_due_threshold")):
        return []
    from planner.timeutil import day_end, local_date

    d = local_date(now_dt)
    minutes = min(max(15, round(n / 6 / 5) * 5), 60)  # ~10 s per card
    a = actions.act(s, "add_task", f"Anki: {n} cards due → {minutes} min review today",
                    {"title": f"Anki reviews ({n} due)", "category": "other", "subject": "Anki", "est": minutes,
                     "deadline": day_end(d).isoformat(), "source": "anki", "source_ref": f"anki:{d.isoformat()}",
                     "tiny": "Open Anki and do 10 cards."}, key=f"anki:{d.isoformat()}", now_dt=now_dt)
    return [f"anki: {a.status}"] if a else []
