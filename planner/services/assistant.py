"""The planner assistant (corner chat). It PROPOSES changes; you apply them.

How it works
------------
1. `chat()` sends the model only what it needs: this week's fixed events, blocks, open
   tasks, deadlines, carry-overs, caps, energy windows, buffers, meals, bedtimes (no
   emails, no other weeks). The model answers JSON: a short reply + `actions`.
2. Every action is checked against a schema (ACTIONS below), then with the SAME validator
   as drag and drop (services/board.py -> planning.check_placement) and the planner rules
   (approved blocks only move for a real gain when the assistant optimises on its own).
3. The page shows each action as a card with Apply / Dismiss. `apply()` re-checks and
   writes. New blocks are *proposed* + pinned: the week still needs your Approve.
4. AI off, rate-limited, offline or talking nonsense -> deterministic rules below
   (same inputs, same suggestions). The app never breaks without the AI.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from sqlalchemy.orm import Session

from planner import settings
from planner.engine.estimate import BY_CATEGORY, clamp_minutes, estimate_minutes
from planner.engine.types import ENERGY_RANK
from planner.llm import adapter
from planner.llm.features import _find_day, _find_time, _norm, parse_edit_rules
from planner.models import Block, Task
from planner.services import board, planning
from planner.services.actionlog import log
from planner.timeutil import (
    WEEKDAYS_EN,
    add_minutes,
    fmt_hhmm,
    fmt_minutes,
    local_date,
    local_dt,
    now,
    parse_hhmm,
    to_local,
    week_days,
)

HISTORY_TURNS = 6
HISTORY_CHARS = 400
CHIPS = {
    "optimise": "Optimise my week",
    "lighten": "Lighten the busiest day",
    "fit": "Where can I fit 2h of maths?",
}
PARTS_OF_DAY = {"morning": ("08:00", "12:00"), "matin": ("08:00", "12:00"), "afternoon": ("13:30", "18:30"),
                "aprem": ("13:30", "18:30"), "apres-midi": ("13:30", "18:30"), "evening": ("18:00", "22:30"),
                "soir": ("18:00", "22:30"), "tonight": ("18:00", "22:30")}

SYSTEM = (
    "You are the planning assistant of Atlas, a week planner for a French engineering student (INSA Lyon). "
    "You behave like a professional planner: deadlines first; the hardest or most demanding work in the "
    "high-energy windows; no long stretches without breaks; spread the load so no day is crushing; keep the "
    "buffers; protect evenings after the wind-down, meals and rest; fixed events NEVER move; approved blocks "
    "only move when the gain is real (at least the 'min_gain_min' of settings). You never change the plan "
    "yourself: you propose actions that the student applies. Use only ids, days and times that exist in the "
    "WEEK JSON. Times are Paris time on a 5-minute grid. Explain each action in ONE short sentence ('why'). "
    "Answer JSON only."
)
SCHEMA_TEXT = """Answer exactly this JSON shape:
{"reply": "1-3 short sentences", "actions": [ ... at most MAX actions ... ]}
Action types (all fields required unless marked optional; "why" = one short sentence):
 {"type":"add_item","title":str,"category":"homework|revision|course|admin|project|personal|other","minutes":int|null,"day":"YYYY-MM-DD","start":"HH:MM","why":str}
 {"type":"place_task","task_id":int,"day":"YYYY-MM-DD","start":"HH:MM","minutes":int,"why":str}
 {"type":"move_block","block_id":int,"day":"YYYY-MM-DD","start":"HH:MM","why":str}
 {"type":"resize_block","block_id":int,"minutes":int,"why":str}
 {"type":"drop_block","block_id":int,"why":str}
 {"type":"estimate_duration","task_id":int,"minutes":int,"why":str}
 {"type":"split_task","task_id":int,"sessions":[{"day":"YYYY-MM-DD","start":"HH:MM","minutes":int}, ...],"why":str}
minutes: 5..240, multiples of 5. No actions needed -> "actions": []."""


# ---------------------------------------------------------------------------
# Estimates (Phase 2 tray / quick-add use this)
# ---------------------------------------------------------------------------
def estimate(s: Session, title: str, category: str) -> tuple[int, str]:
    """(minutes, source) for something added without a duration. source: 'ai' | 'heuristic'."""
    fallback = estimate_minutes(title, category)
    if not (settings.get(s, "assistant_enabled") and settings.get(s, "assistant_ai_estimates")):
        return fallback, "heuristic"
    llm = adapter.get_llm(s)
    if llm.name == "off" or not title.strip():
        return fallback, "heuristic"
    out = adapter.parse_json(llm.complete(
        f"How many minutes is one focused work session for this {category} item: {title[:200]!r}? "
        'Answer JSON only: {"minutes": int} (5-240, a multiple of 5).', SYSTEM, want_json=True))
    m = out.get("minutes") if isinstance(out, dict) else None
    if isinstance(m, (int, float)) and not isinstance(m, bool) and 5 <= m <= 240:
        return clamp_minutes(m), "ai"
    return fallback, "heuristic"


# ---------------------------------------------------------------------------
# Action schema
# ---------------------------------------------------------------------------
def _is_int(v, lo=None, hi=None) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and (lo is None or v >= lo) and (hi is None or v <= hi)


def _day(v) -> date | None:
    try:
        return date.fromisoformat(v) if isinstance(v, str) else None
    except ValueError:
        return None


def _hhmm(v) -> time | None:
    if not isinstance(v, str) or not re.fullmatch(r"\d{1,2}:\d{2}", v):
        return None
    try:
        return parse_hhmm(v)
    except ValueError:
        return None


def _minutes_ok(v) -> bool:
    return _is_int(v, 5, 240) and v % 5 == 0


FIELDS = {  # type -> required fields
    "add_item": ("title", "day", "start"),
    "place_task": ("task_id", "day", "start", "minutes"),
    "move_block": ("block_id", "day", "start"),
    "resize_block": ("block_id", "minutes"),
    "drop_block": ("block_id",),
    "estimate_duration": ("task_id", "minutes"),
    "split_task": ("task_id", "sessions"),
}


def parse_action(raw) -> tuple[dict, str]:
    """(clean action, '' ) or (whatever we got, reason it's not a valid action)."""
    if not isinstance(raw, dict):
        return {"type": "?"}, "Not an action."
    typ = raw.get("type")
    if typ not in FIELDS:
        return {"type": str(typ)[:40]}, f"Unknown action “{str(typ)[:40]}”."
    missing = [f for f in FIELDS[typ] if raw.get(f) in (None, "")]
    if missing:
        return {"type": typ}, f"Missing {', '.join(missing)}."
    a = {"type": typ, "why": str(raw.get("why") or "")[:200].strip()}
    for k in ("task_id", "block_id"):
        if k in FIELDS[typ]:
            if not _is_int(raw[k], 1):
                return a, f"Bad {k}."
            a[k] = raw[k]
    if "day" in FIELDS[typ]:
        d, t = _day(raw.get("day")), _hhmm(raw.get("start"))
        if d is None or t is None:
            return a, "Day must be YYYY-MM-DD and start HH:MM."
        a["day"], a["start"] = d.isoformat(), fmt_hhmm(t)
    if typ in ("place_task", "resize_block", "estimate_duration") or (typ == "add_item" and raw.get("minutes") is not None):
        if not _minutes_ok(raw.get("minutes")):
            return a, "Minutes must be 5–240, a multiple of 5."
        a["minutes"] = raw["minutes"]
    if typ == "add_item":
        title = raw.get("title")
        if not isinstance(title, str) or not title.strip():
            return a, "The new item needs a title."
        a["title"] = title.strip()[:120]
        a["category"] = raw.get("category") if raw.get("category") in BY_CATEGORY else "other"
        a.setdefault("minutes", None)
    if typ == "split_task":
        ss = raw.get("sessions")
        if not isinstance(ss, list) or not 1 <= len(ss) <= 3:
            return a, "A split needs 1 to 3 sessions."
        clean = []
        for x in ss:
            d = _day(x.get("day")) if isinstance(x, dict) else None
            t = _hhmm(x.get("start")) if isinstance(x, dict) else None
            if d is None or t is None or not _minutes_ok(x.get("minutes")):
                return a, "Each session needs a day, a start and 5–240 minutes."
            clean.append({"day": d.isoformat(), "start": fmt_hhmm(t), "minutes": x["minutes"]})
        a["sessions"] = sorted(clean, key=lambda x: (x["day"], x["start"]))
    return a, ""


# ---------------------------------------------------------------------------
# Checking an action (never writes)
# ---------------------------------------------------------------------------
@dataclass
class Card:
    id: int
    action: dict
    ok: bool
    reason: str = ""
    text: str = ""
    why: str = ""
    needs_confirm: bool = False  # touches an approved block (your Apply click is the confirmation)


def _when(day: str, start: str, minutes: int | None = None) -> str:
    d = date.fromisoformat(day)
    end = f"–{fmt_hhmm(add_minutes(local_dt(d, parse_hhmm(start)), minutes))}" if minutes else ""
    return f"{WEEKDAYS_EN[d.weekday()]} {d.day} {start}{end}"


def _open_block(s: Session, block_id: int) -> Block | None:
    b = s.get(Block, block_id)
    return b if b and b.result is None and b.state in planning.WORK_STATES else None


def _slot_check(s: Session, ws: date, day: str, start: str, minutes: int, now_dt: datetime,
                ignore: int | None = None) -> str:
    d = date.fromisoformat(day)
    if d not in week_days(ws):
        return "That day isn't in this week."
    st = local_dt(d, parse_hhmm(start))
    if st < now_dt:
        return "That time has passed."
    return "; ".join(planning.check_placement(s, st, minutes, ignore_block_id=ignore))


def _gain_in(action: dict, a0: datetime, a1: datetime) -> int:
    """Minutes of new work this action puts inside [a0, a1) (the time an approved block frees)."""
    sessions = action.get("sessions") or ([action] if action.get("type") in ("add_item", "place_task") else [])
    got = 0
    for x in sessions:
        m = x.get("minutes") or 0
        st = local_dt(date.fromisoformat(x["day"]), parse_hhmm(x["start"]))
        en = add_minutes(st, m)
        got += max(0, int((min(en, a1) - max(st, a0)).total_seconds() // 60))
    return got


def check_action(s: Session, ws: date, action: dict, now_dt: datetime | None = None, strict: bool = False,
                 batch: list[dict] | None = None) -> Card:
    """Validate one parsed action. strict=True (the assistant optimising on its own): an approved block
    only moves if the other actions of the answer put >= replan_min_gain_min of work in the freed time."""
    now_dt = now_dt or now()
    typ = action["type"]
    why = action.get("why", "")
    card = Card(0, action, False, why=why)
    if typ == "add_item":
        minutes = action.get("minutes") or estimate_minutes(action["title"], action["category"])
        card.text = f"➕ {action['title']} · {_when(action['day'], action['start'], minutes)}" + (
            "" if action.get("minutes") else f" (~{fmt_minutes(minutes)} est.)")
        card.reason = _slot_check(s, ws, action["day"], action["start"], minutes, now_dt)
    elif typ in ("place_task", "split_task", "estimate_duration"):
        t = s.get(Task, action["task_id"])
        if t is None or t.status != "open":
            card.reason, card.text = "Unknown or closed task.", f"Task #{action['task_id']}"
            return card
        if typ == "estimate_duration":
            card.text = f"⏱ {t.title}: {fmt_minutes(t.est_minutes)} → ~{fmt_minutes(action['minutes'])} (est.)"
            return Card(0, action, True, "", card.text, why)
        sessions = action.get("sessions") or [action]
        parts = []
        buf = int(settings.get(s, "buffer_between_min"))
        prev_end = None
        for x in sessions:
            err = _slot_check(s, ws, x["day"], x["start"], x["minutes"], now_dt)
            st = local_dt(date.fromisoformat(x["day"]), parse_hhmm(x["start"]))
            if not err and prev_end and st < add_minutes(prev_end, buf):
                err = f"Two sessions are closer than {buf} min."
            if err:
                card.reason = err
                break
            prev_end = add_minutes(st, x["minutes"])
            parts.append(_when(x["day"], x["start"], x["minutes"]))
        icon = "✂️" if typ == "split_task" else "➕"
        card.text = f"{icon} {t.title} · " + (" + ".join(parts) if parts else _when(sessions[0]["day"], sessions[0]["start"]))
    elif typ in ("move_block", "resize_block", "drop_block"):
        b = _open_block(s, action["block_id"])
        if b is None:
            card.reason, card.text = "Unknown block (or already checked in).", f"Block #{action['block_id']}"
            return card
        card.needs_confirm = b.state == "approved"
        old = to_local(b.start)
        if typ == "drop_block":
            card.text = f"🗑 {b.title} · {_when(old.date().isoformat(), fmt_hhmm(old))} (the task stays open)"
            return Card(0, action, True, "", card.text, why, card.needs_confirm)
        if typ == "resize_block":
            card.text = f"↕️ {b.title}: {fmt_minutes(b.minutes)} → {fmt_minutes(action['minutes'])}"
            card.reason = "; ".join(planning.check_placement(s, b.start, action["minutes"], ignore_block_id=b.id))
        else:
            card.text = f"↔️ {b.title}: {_when(old.date().isoformat(), fmt_hhmm(old))} → {_when(action['day'], action['start'])}"
            card.reason = _slot_check(s, ws, action["day"], action["start"], b.minutes, now_dt, ignore=b.id)
            if not card.reason and strict and b.state == "approved":
                thr = int(settings.get(s, "replan_min_gain_min"))
                gain = sum(_gain_in(o, b.start, b.end) for o in (batch or []) if o is not action)
                if gain < thr:
                    card.reason = (f"This block is approved: moving it gains less than {thr} min of useful time, "
                                   "so it stays.")
    card.ok = not card.reason
    return card


# ---------------------------------------------------------------------------
# Applying (after your click)
# ---------------------------------------------------------------------------
@dataclass
class Applied:
    ok: bool
    reason: str = ""
    undo: dict | None = None  # for the Week page's undo stack


def apply(s: Session, ws: date, raw: dict, now_dt: datetime | None = None) -> Applied:
    """Apply ONE action you clicked. Re-parsed and re-checked first: the page could be stale."""
    now_dt = now_dt or now()
    action, err = parse_action(raw)
    if err:
        return Applied(False, err)
    card = check_action(s, ws, action, now_dt)
    if not card.ok:
        return Applied(False, card.reason)
    typ = action["type"]
    out = Applied(True)
    if typ == "add_item":
        d, st = date.fromisoformat(action["day"]), parse_hhmm(action["start"])
        r = board.quick_add(s, ws, action["title"], action["category"], action.get("minutes"), d, st, now_dt=now_dt)
        if not r.ok:
            return Applied(False, r.reason)
        out.undo = {"type": "add", "item": f"task:{r.task_id}", "block": r.block_id,
                    "to": {"day": action["day"], "start": action["start"], "minutes": r.minutes}}
    elif typ in ("place_task", "split_task"):
        undo = []
        for x in action.get("sessions") or [action]:
            r = board.place_block(s, ws, f"task:{action['task_id']}", date.fromisoformat(x["day"]),
                                  parse_hhmm(x["start"]), x["minutes"], now_dt=now_dt)
            if not r.ok:
                return Applied(False, r.reason)
            undo.append({"type": "add", "item": f"task:{action['task_id']}", "block": r.block_id,
                         "to": {"day": x["day"], "start": x["start"], "minutes": x["minutes"]}})
        out.undo = undo[0] if len(undo) == 1 else {"type": "many", "items": undo}
    elif typ == "move_block":
        b = s.get(Block, action["block_id"])
        old = to_local(b.start)
        frm = {"day": old.date().isoformat(), "start": fmt_hhmm(old), "minutes": b.minutes}
        r = board.place_block(s, ws, f"block:{b.id}", date.fromisoformat(action["day"]), parse_hhmm(action["start"]),
                              b.minutes, now_dt=now_dt, confirmed=True)  # your Apply click = the confirmation
        if not r.ok:
            return Applied(False, r.reason)
        out.undo = {"type": "move", "block": b.id, "from": frm,
                    "to": {"day": action["day"], "start": action["start"], "minutes": b.minutes}}
    elif typ == "resize_block":
        b = s.get(Block, action["block_id"])
        old = to_local(b.start)
        frm = {"day": old.date().isoformat(), "start": fmt_hhmm(old), "minutes": b.minutes}
        errors = planning.move_block(s, b.id, b.start, action["minutes"])
        if errors:
            return Applied(False, "; ".join(errors))
        out.undo = {"type": "move", "block": b.id, "from": frm, "to": {**frm, "minutes": action["minutes"]}}
    elif typ == "drop_block":
        planning.drop_block(s, action["block_id"])
    elif typ == "estimate_duration":
        t = s.get(Task, action["task_id"])
        if not planning.has_started(t):
            t.remaining_minutes = action["minutes"]
        t.est_minutes, t.est_source = action["minutes"], "ai"
    log(s, "assistant_apply", {"action": action})
    s.flush()
    return out


# ---------------------------------------------------------------------------
# What the model sees (this week only)
# ---------------------------------------------------------------------------
def context(s: Session, ws: date, now_dt: datetime) -> dict:
    days = week_days(ws)
    lo, hi = local_dt(days[0], time(0, 0)), local_dt(days[-1] + timedelta(days=1), time(0, 0))

    def hm(dt):
        return fmt_hhmm(to_local(dt))

    fixed = [{"title": b.label[:60], "kind": b.kind, "day": local_date(b.start).isoformat(), "start": hm(b.start),
              "end": hm(b.end)} for b in planning.all_busy(s, days) if b.kind != "routine"]
    blocks = [{"id": b.id, "title": b.title[:80], "kind": b.kind, "state": b.state, "pinned": b.pinned,
               "done": b.result, "day": local_date(b.start).isoformat(), "start": hm(b.start), "minutes": b.minutes,
               "task_id": b.task_id} for b in planning.week_blocks(s, ws)]
    ratios = planning.estimate_ratios(s)
    tasks = []
    for t in planning.plannable_tasks(s, ws, now_dt)[:40]:
        tasks.append({"id": t.id, "title": t.title[:80], "category": t.category, "priority": t.base_priority,
                      "minutes_left": planning.effective_remaining(t, ratios),
                      "minutes_unplanned": planning.schedulable_minutes(t, ws, ratios),
                      "deadline": to_local(t.deadline).strftime("%Y-%m-%d %H:%M") if t.deadline else None,
                      "carried": t.carry_count, "estimated": bool(t.est_source)})
    cap = planning.capacity(s, ws)
    windows = [{"day": local_date(w.start).isoformat(), "start": hm(w.start), "end": hm(w.end), "energy": w.energy}
               for w in planning.energy_windows(s, days, ws)]
    sett = {
        "buffer_min": settings.get(s, "buffer_between_min"), "max_block_min": settings.get(s, "max_block_min"),
        "min_gain_min": settings.get(s, "replan_min_gain_min"), "wake": settings.get(s, "wake_time"),
        "bedtime": settings.get(s, "bedtime"), "wind_down_min": settings.get(s, "wind_down_min"),
        "meals": [{k: m[k] for k in ("title", "start", "end")} for m in settings.get(s, "meals")],
        "energy_windows": windows,
    }
    return {
        "week": [d.isoformat() for d in days],
        "now": to_local(max(now_dt, lo)).strftime("%Y-%m-%d %H:%M") if now_dt < hi else None,
        "fixed": fixed, "blocks": blocks, "tasks": tasks, "settings": sett,
        "load": {d.isoformat(): {"planned": u, "cap": c} for d, (u, c) in cap.per_day.items()},
    }


def _history_text(history: list[dict] | None) -> str:
    lines = []
    for h in (history or [])[-HISTORY_TURNS:]:
        if isinstance(h, dict) and isinstance(h.get("text"), str):
            who = "Student" if h.get("role") == "user" else "Assistant"
            lines.append(f"{who}: {h['text'][:HISTORY_CHARS]}")
    return "\n".join(lines) or "(none)"


# ---------------------------------------------------------------------------
# Chat
# ---------------------------------------------------------------------------
@dataclass
class ChatResult:
    reply: str
    cards: list[Card] = field(default_factory=list)
    source: str = "heuristic"  # the provider that answered, or 'heuristic'
    notice: str = ""  # why the AI didn't answer (rate limit, offline, …)


NOTICES = {
    "rate_limit": "The free AI limit is reached for now (it resets later). I used my built-in rules instead.",
    "offline": "I can't reach the AI right now (offline?). I used my built-in rules instead.",
    "error": "The AI didn't answer properly, so I used my built-in rules instead.",
    "garbage": "The AI's answer didn't make sense, so I used my built-in rules instead.",
}


def chat(s: Session, ws: date, message: str, history: list[dict] | None = None, chip: str | None = None,
         now_dt: datetime | None = None) -> ChatResult:
    """Answer one message. Never writes anything (cards only)."""
    now_dt = now_dt or now()
    message = (CHIPS.get(chip or "") or message or "").strip()[:500]
    if not settings.get(s, "assistant_enabled"):
        return ChatResult("The assistant is switched off (Settings → Assistant).")
    if not message:
        return ChatResult("Ask me to move, add or lighten something, or tap a suggestion.")
    max_actions = int(settings.get(s, "assistant_max_actions"))
    strict = chip in ("optimise", "lighten") or bool(re.search(r"optimi[sz]e|lighten|lighter|busiest", _norm(message)))
    llm = adapter.get_llm(s)
    notice = ""
    if llm.name != "off":
        prompt = (SCHEMA_TEXT.replace("MAX", str(max_actions)) + "\n\nWEEK JSON:\n"
                  + json.dumps(context(s, ws, now_dt), ensure_ascii=False, separators=(",", ":"))
                  + "\n\nCONVERSATION SO FAR:\n" + _history_text(history) + "\n\nREQUEST: " + message)
        out = adapter.parse_json(llm.complete(prompt, SYSTEM, want_json=True))
        if isinstance(out, dict) and isinstance(out.get("actions", []), list) and isinstance(out.get("reply", ""), str):
            raws = out.get("actions", [])[:max_actions]
            return ChatResult(str(out.get("reply") or "Here's what I suggest.")[:600],
                              _cards(s, ws, raws, now_dt, strict), llm.name)
        notice = NOTICES.get(llm.last_error or "garbage", NOTICES["error"])
    else:
        notice = "The AI is off (LLM_PROVIDER in .env), so I'm using my built-in rules."
    reply, raws = fallback(s, ws, message, chip, now_dt)
    return ChatResult(reply, _cards(s, ws, raws[:max_actions], now_dt, strict), "heuristic", notice)


def _cards(s: Session, ws: date, raws: list, now_dt: datetime, strict: bool) -> list[Card]:
    parsed = [parse_action(r) for r in raws]
    batch = [a for a, err in parsed if not err]
    cards = []
    for i, (a, err) in enumerate(parsed):
        c = Card(i, a, False, err, f"⚠️ {a.get('type', '?')}", a.get("why", "")) if err else \
            check_action(s, ws, a, now_dt, strict, batch)
        c.id = i
        cards.append(c)
    return cards


# ---------------------------------------------------------------------------
# Built-in rules (no AI): deterministic
# ---------------------------------------------------------------------------
def _free_starts(s: Session, ws: date, minutes: int, now_dt: datetime, days: list[date] | None = None,
                 ranges: list[tuple[datetime, datetime, str]] | None = None, avoid: list[tuple[datetime, datetime]] = (),
                 deadline: datetime | None = None, ignore: int | None = None):
    """Valid start times, best first: energy windows (high energy first), then day and time order."""
    days = days or week_days(ws)
    if ranges is None:
        ranges = [(w.start, w.end, w.energy) for w in planning.energy_windows(s, days, ws)]
        ranges.sort(key=lambda r: (ENERGY_RANK.get(r[2], 1), r[0]))
    buf = int(settings.get(s, "buffer_between_min"))
    lead = add_minutes(now_dt, int(settings.get(s, "lead_min")))
    for a, z, _ in ranges:
        st = a
        while add_minutes(st, minutes) <= z:
            en = add_minutes(st, minutes)
            if st >= lead and (deadline is None or en <= deadline) \
                    and not any(st < add_minutes(y, buf) and add_minutes(x, -buf) < en for x, y in avoid) \
                    and not planning.check_placement(s, st, minutes, ignore_block_id=ignore):
                yield st
            st = add_minutes(st, 15)


def _loads(s: Session, ws: date) -> dict[date, tuple[int, int]]:
    return dict(planning.capacity(s, ws).per_day)


def _fallback_optimise(s: Session, ws: date, now_dt: datetime, limit: int) -> tuple[str, list[dict]]:
    rows = [r for sec in ("tasks", "courses", "reminders") for r in board.tray(s, ws, now_dt)[sec] if not r.placed]
    rows.sort(key=lambda r: (r.deadline is None, r.deadline.timestamp() if r.deadline else 0, r.task_id, r.part))
    loads = {d: u for d, (u, _) in _loads(s, ws).items()}
    caps = {d: c for d, (_, c) in _loads(s, ws).items()}
    chosen: list[tuple[datetime, datetime]] = []
    actions = []
    for r in rows:
        if len(actions) >= limit:
            break
        for st in _free_starts(s, ws, r.minutes, now_dt, avoid=chosen, deadline=r.deadline):
            d = local_date(st)
            if loads.get(d, 0) + r.minutes > caps.get(d, 0):
                continue  # keep the day under its cap: spread the load
            en = add_minutes(st, r.minutes)
            chosen.append((st, en))
            loads[d] = loads.get(d, 0) + r.minutes
            due = f"due {WEEKDAYS_EN[local_date(r.deadline).weekday()]} — placed before it" if r.deadline else "no deadline"
            actions.append({"type": "place_task", "task_id": r.task_id, "day": d.isoformat(), "start": fmt_hhmm(st),
                            "minutes": r.minutes, "why": f"{r.name}: {due}, in the best free slot under the day's cap."})
            break
    if not actions:
        return "Your week already holds everything that fits. Nothing to add.", []
    return f"{len(actions)} session(s) placed in free time, deadlines first, days kept under their caps.", actions


def _fallback_lighten(s: Session, ws: date, message: str, now_dt: datetime) -> tuple[str, list[dict]]:
    loads = _loads(s, ws)
    days = week_days(ws)
    target = _find_day(_norm(message), days, local_date(now_dt) + timedelta(days=1))
    future = [d for d in days if d >= local_date(now_dt)]
    if target is None:
        if not future:
            return "This week is over.", []
        target = max(future, key=lambda d: (loads[d][0], -d.toordinal()))
    blocks = [b for b in planning.week_blocks(s, ws) if local_date(b.start) == target and b.result is None
              and not b.pinned and b.kind != "gym" and b.start > now_dt]
    if not blocks:
        return f"{WEEKDAYS_EN[target.weekday()]} has nothing I can move (fixed events and pinned blocks stay).", []
    b = min(blocks, key=lambda x: (x.state == "approved", x.score, x.start, x.id))  # proposed and light first
    others = sorted((d for d in future if d != target), key=lambda d: (loads[d][0], d))
    for d in others:
        if loads[d][0] + b.minutes > loads[d][1]:
            continue
        for st in _free_starts(s, ws, b.minutes, now_dt, days=[d], ignore=b.id):
            why = (f"{WEEKDAYS_EN[target.weekday()]} has {fmt_minutes(loads[target][0])} planned, "
                   f"{WEEKDAYS_EN[d.weekday()]} only {fmt_minutes(loads[d][0])}.")
            return f"Moving the lightest block off {WEEKDAYS_EN[target.weekday()]}.", [
                {"type": "move_block", "block_id": b.id, "day": d.isoformat(), "start": fmt_hhmm(st), "why": why}]
    return f"No lighter day has room for “{b.title}” this week.", []


def _fallback_fit(s: Session, ws: date, message: str, now_dt: datetime, limit: int) -> tuple[str, list[dict]]:
    t = _norm(message)
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(h|heures?|hours?)\b", t)
    total = int(float(m.group(1).replace(",", ".")) * 60) if m else 0
    if not total:
        m = re.search(r"(\d{2,3})\s*(?:min|mn|minutes)\b", t)
        total = int(m.group(1)) if m else 60
    total = max(15, min(total, 8 * 60))
    sm = re.search(r"\b(?:of|de|d')\s*([a-z]{3,})", t)
    subject = sm.group(1) if sm else ""
    task = None
    if subject:
        for x in planning.plannable_tasks(s, ws, now_dt):
            if subject in _norm(x.title) or subject in _norm(x.subject or ""):
                task = x
                break
    max_block = int(settings.get(s, "max_block_min"))
    chunks = board.split_sessions(total, max_block)
    while len(chunks) < -(-total // max_block):  # more than 3 sessions needed: add more of max_block
        chunks.append(min(max_block, total - sum(chunks)))
    chosen: list[tuple[datetime, datetime]] = []
    used_days: set[date] = set()
    actions = []
    for c in chunks[:limit]:
        for st in _free_starts(s, ws, c, now_dt, avoid=chosen):
            if local_date(st) in used_days:
                continue  # one session per day: spaced practice
            chosen.append((st, add_minutes(st, c)))
            used_days.add(local_date(st))
            base = {"day": local_date(st).isoformat(), "start": fmt_hhmm(st), "minutes": c,
                    "why": "A free slot in an energy window, one session per day."}
            actions.append({"type": "place_task", "task_id": task.id, **base} if task else
                           {"type": "add_item", "title": f"{subject.title() or 'Study'} session", "category": "revision",
                            **base})
            break
    if not actions:
        return f"I found no free slot for {fmt_minutes(total)} this week.", []
    got = sum(a["minutes"] for a in actions)
    return f"Room for {fmt_minutes(got)}" + (f" of {subject}" if subject else "") + \
        (" (not all of it)." if got < total else "."), actions


def _fallback_add(s: Session, ws: date, message: str, now_dt: datetime) -> tuple[str, list[dict]] | None:
    t = _norm(message)
    if not re.match(r"\s*(add|ajoute|ajouter|put|plan)\b", t):
        return None
    m = re.search(r"(\d{1,3})\s*-?\s*(?:min|mn|minutes)\b", t)
    h = re.search(r"(\d(?:[.,]\d)?)\s*-?\s*h\b", t)
    minutes = int(m.group(1)) if m else (int(float(h.group(1).replace(",", ".")) * 60) if h else None)
    what = re.sub(r"^\s*(add|ajoute|ajouter|put|plan)\s+(an?|une?|des)?\s*", "", t)
    what = re.sub(r"\d{1,3}\s*-?\s*(min|mn|minutes|h)\b", "", what)
    what = re.split(r"\b(today|tomorrow|tonight|demain|aujourd'hui|on|le|at|a|this|next|morning|afternoon|evening|"
                    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|lundi|mardi|mercredi|jeudi|vendredi|"
                    r"samedi|dimanche|matin|soir)\b", what)[0]
    title = re.sub(r"\s+", " ", what).strip(" -,.") or "New task"
    title = title[0].upper() + title[1:]
    days = week_days(ws)
    tomorrow = local_date(now_dt) + timedelta(days=1)
    if re.search(r"\b(today|tonight|aujourd'hui|ce soir)\b", t):
        d = local_date(now_dt)
    else:
        d = _find_day(t, days, tomorrow)
    if d is None or d not in days:
        return "Which day? Try “add a 30-min email session tomorrow morning”.", []
    category = "admin" if re.search(r"mail|call|appel|admin|caf|paper", t) else "other"
    minutes = clamp_minutes(minutes) if minutes else estimate_minutes(title, category)
    tm = _find_time(t)
    part = next((v for k, v in PARTS_OF_DAY.items() if re.search(rf"\b{k}\b", t)), None)
    if tm:
        ranges = [(local_dt(d, tm), add_minutes(local_dt(d, tm), minutes), "medium")]
    elif part:
        ranges = [(local_dt(d, parse_hhmm(part[0])), local_dt(d, parse_hhmm(part[1])), "medium")]
    else:
        ranges = None
    st = next(_free_starts(s, ws, minutes, now_dt, days=[d], ranges=ranges), None)
    if st is None:
        return f"No free {fmt_minutes(minutes)} on {WEEKDAYS_EN[d.weekday()]} " + ("then." if (tm or part) else "."), []
    return "Here's a slot for it.", [{"type": "add_item", "title": title, "category": category, "minutes": minutes,
                                     "day": d.isoformat(), "start": fmt_hhmm(st),
                                     "why": "The first free slot that keeps the buffers."}]


def fallback(s: Session, ws: date, message: str, chip: str | None, now_dt: datetime) -> tuple[str, list[dict]]:
    """Deterministic answers for the chips and simple commands (no AI)."""
    limit = int(settings.get(s, "assistant_max_actions"))
    t = _norm(message)
    if chip == "optimise" or re.search(r"optimi[sz]e", t):
        return _fallback_optimise(s, ws, now_dt, limit)
    if chip == "lighten" or re.search(r"\b(lighten|lighter|busiest|alleg|moins charge)", t):
        return _fallback_lighten(s, ws, message, now_dt)
    if chip == "fit" or re.search(r"\b(where can i fit|fit|caser|ou mettre)\b", t):
        return _fallback_fit(s, ws, message, now_dt, limit)
    added = _fallback_add(s, ws, message, now_dt)
    if added is not None:
        return added
    blocks = [(b.id, b.title, to_local(b.start)) for b in planning.week_blocks(s, ws) if b.result is None]
    days = week_days(ws)
    prop = parse_edit_rules(message, blocks, days, local_date(now_dt) + timedelta(days=1), to_local(now_dt).tzinfo)
    if prop is not None:
        if prop.op == "drop":
            return "Drop it?", [{"type": "drop_block", "block_id": prop.block_id, "why": "You asked to drop it."}]
        if prop.op == "resize":
            return "Resize it?", [{"type": "resize_block", "block_id": prop.block_id, "minutes": clamp_minutes(prop.minutes),
                                   "why": "You asked for this length."}]
        st = prop.new_start
        part = next((v for k, v in PARTS_OF_DAY.items() if re.search(rf"\b{k}\b", t)), None)
        if part and _find_time(t) is None:  # "Thursday evening": the first free time that evening
            d, blk = st.date(), s.get(Block, prop.block_id)
            rng = [(local_dt(d, parse_hhmm(part[0])), local_dt(d, parse_hhmm(part[1])), "medium")]
            st = to_local(next(_free_starts(s, ws, blk.minutes, now_dt, days=[d], ranges=rng, ignore=blk.id), st))
        return "Move it?", [{"type": "move_block", "block_id": prop.block_id, "day": st.date().isoformat(),
                             "start": fmt_hhmm(st), "why": "You asked for this time."}]
    return ("I can move, resize, drop or add blocks, and fill or lighten your week. Try “move the physics session to "
            "Thursday evening”, “make Wednesday lighter” or a suggestion below."), []

