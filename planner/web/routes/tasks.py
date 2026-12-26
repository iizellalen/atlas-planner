"""Tasks: quick capture, the list, and a full edit page per task."""

from __future__ import annotations

from datetime import time

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from planner.engine.templates import default_tiny_step
from planner.llm import features as llm
from planner.models import Task
from planner.services import catalog, goals
from planner.services.actionlog import log
from planner.subjects import load_rules
from planner.timeutil import local_date, local_dt
from planner.web.deps import CATEGORIES, back, db, fbool, fint, flash, fstr, parse_date, redirect, render

router = APIRouter()
STATUSES = ["open", "done", "dropped", "missed"]


@router.get("/tasks", response_class=HTMLResponse)
def tasks_page(request: Request, show: str = "open", auto: int = 0):
    with db() as s:
        q = select(Task).order_by(Task.status, Task.deadline.is_(None), Task.deadline, Task.id)
        tasks = [t for t in s.scalars(q) if show == "all" or t.status == "open"]
        if not auto:
            tasks = [t for t in tasks if t.source == "manual"]
        return render(request, "tasks.html", tasks=tasks, show=show, auto=auto, subjects=load_rules().subject_names)


@router.post("/tasks/add")
async def task_add(request: Request):
    form = await request.form()
    title = fstr(form, "title")
    if not title:
        flash(request, "A task needs a title.", "warn")
        return redirect(back(request, "/tasks"))
    dl = parse_date(fstr(form, "deadline")) if fbool(form, "has_deadline") else None
    with db() as s:
        catalog.add_task(
            s, title, fstr(form, "subject"), fstr(form, "category") or "other",
            local_dt(dl, time(23, 59)) if dl else None, fint(form, "est", 60, 5, 1200), fint(form, "priority", 2, 1, 4),
            fstr(form, "tiny"), fstr(form, "low"),
        )
    flash(request, f"Added “{title}”.")
    return redirect(back(request, "/tasks"))


@router.get("/tasks/{task_id}", response_class=HTMLResponse)
def task_edit_page(request: Request, task_id: int):
    with db() as s:
        t = s.get(Task, task_id)
        if t is None:
            return redirect("/tasks")
        sug, sug_for, sug_llm = (request.session.pop(k, None) for k in ("tiny_suggest", "tiny_for", "tiny_llm"))
        return render(request, "task_edit.html", t=t, subjects=load_rules().subject_names, statuses=STATUSES,
                      deadline=local_date(t.deadline) if t.deadline else None, goal_tags=goals.known_tags(s),
                      suggested=sug if sug_for == task_id else None, suggested_llm=bool(sug_llm))


@router.post("/tasks/{task_id}/tiny")
def task_tiny(request: Request, task_id: int):
    """'Suggest' button: LLM if on (validated), else the rule-based default. Not saved until you press Save."""
    with db() as s:
        t = s.get(Task, task_id)
        if t is None:
            return redirect("/tasks")
        step, from_llm = llm.suggest_tiny_step(t.title, t.category, default_tiny_step(t.category, t.title))
    request.session.update(tiny_suggest=step, tiny_for=task_id, tiny_llm=from_llm)
    return redirect(f"/tasks/{task_id}")


@router.post("/tasks/{task_id}")
async def task_save(request: Request, task_id: int):
    form = await request.form()
    with db() as s:
        t = s.get(Task, task_id)
        if t is None:
            return redirect("/tasks")
        dl = parse_date(fstr(form, "deadline"))
        new_deadline = local_dt(dl, time(23, 59)) if dl else None
        t.title = fstr(form, "title") or t.title
        t.subject = fstr(form, "subject")
        t.category = fstr(form, "category") if fstr(form, "category") in CATEGORIES else t.category
        # keep the exact time of an existing deadline if only other fields changed
        if new_deadline is None or t.deadline is None or local_date(t.deadline) != local_date(new_deadline):
            t.deadline = new_deadline
        t.base_priority = fint(form, "priority", t.base_priority, 1, 4)
        new_est = fint(form, "est", t.est_minutes, 5, 1200)
        new_rem = fint(form, "remaining", t.remaining_minutes, 0, 1200)
        if new_est != t.est_minutes and t.remaining_minutes == t.est_minutes and new_rem == t.remaining_minutes:
            new_rem = new_est  # not started yet -> remaining follows the estimate
        t.est_minutes, t.remaining_minutes = new_est, new_rem
        t.tiny_step = fstr(form, "tiny")
        t.goal_tag = fstr(form, "goal_tag").lstrip("#").strip().lower()[:40]
        t.low_energy_version = fstr(form, "low")
        t.committed = fbool(form, "committed")
        status = fstr(form, "status")
        t.status = status if status in STATUSES else t.status
        log(s, "edit_task", {"task_id": t.id})
    flash(request, "Saved. Regenerate the week proposal to use the changes.")
    return redirect(back(request, f"/tasks/{task_id}"))
