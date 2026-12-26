"""'Why this plan?' facts and plan edits written in words (Week page)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from planner import config, settings
from planner.llm import features as llm
from planner.models import Block
from planner.services import planning
from planner.timeutil import WEEKDAYS_EN, fmt_dt, fmt_minutes, local_date, now, to_local, week_days


def week_facts(s: Session, ws: date) -> list[str]:
    """True sentences about week ws, built by Python (the LLM may only rephrase them)."""
    blocks = planning.week_blocks(s, ws)
    if not blocks:
        return []
    cap = planning.capacity(s, ws)
    facts = [f"{len(blocks)} blocks, {cap.used / 60:.1f} of {cap.cap / 60:.1f} study hours used."]
    tmpl = planning.week_template_name(s, ws)
    if tmpl != "normal":
        facts.append(f"This is planned as a {tmpl} week.")
    kinds = Counter(b.kind for b in blocks)
    rev = kinds.get("revision", 0)
    if rev:
        facts.append(f"{rev} revision sessions, spaced before the exam and closed-book first.")
    gym = [b for b in blocks if b.kind == "gym"]
    if gym:
        facts.append("Gym on " + ", ".join(f"{WEEKDAYS_EN[local_date(b.start).weekday()]} ({b.title.replace('Gym — ', '')})" for b in gym)
                     + ": the lightest days, never close to bedtime.")
    busiest = max(cap.per_day.items(), key=lambda kv: kv[1][0])
    facts.append(f"Busiest day: {WEEKDAYS_EN[busiest[0].weekday()]} with {fmt_minutes(busiest[1][0])} of study.")
    carried = {b.task_id for b in blocks if b.task and b.task.carry_count}
    if carried:
        facts.append(f"{len(carried)} carried-over task(s) are placed first, they are more urgent now.")
    campus = sum(1 for b in blocks if b.energy == "campus")
    if campus:
        facts.append(f"{campus} block(s) use free time on campus, so evenings stay lighter.")
    crunch_ids, _ = planning.crunch_for_days(s, week_days(ws))
    if crunch_ids:
        facts.append("Exam crunch: revision comes first, backlog slots and low-priority courses wait.")
    warnings = settings.get_kv(s, f"warnings:{ws.isoformat()}", []) or []
    over = [w for w in warnings if w.startswith("Overload")]
    if over:
        facts.append(f"{len(over)} piece(s) of work did not fit and wait for next week.")
    return facts


def explain(s: Session, ws: date) -> tuple[list[str], bool]:
    facts = week_facts(s, ws)
    if not settings.get(s, "llm_explain_week"):
        return facts[:5], False
    return llm.explain_week(facts)


# ---------------------------------------------------------------- edits in words
@dataclass
class EditPreview:
    ok: bool
    text: str  # what will happen, in plain words
    errors: list[str]
    proposal: llm.EditProposal | None = None


def _open_blocks(s: Session, ws: date) -> list[tuple[int, str, datetime]]:
    return [(b.id, b.title, to_local(b.start)) for b in planning.week_blocks(s, ws) if b.result is None and b.end > now()]


def understand(s: Session, ws: date, text: str) -> EditPreview:
    blocks = _open_blocks(s, ws)
    days = week_days(ws)
    tomorrow = local_date(now()) + timedelta(days=1)
    prop = llm.parse_edit_rules(text, blocks, days, tomorrow, config.TZ) or llm.parse_edit_llm(text, blocks, days, config.TZ)
    if prop is None:
        return EditPreview(False, "", ["I didn't understand which block or when. Try: “move gym to Thursday 18:00”, "
                                       "“drop révision séries”, “shorten DM to 30 min”."])
    b = s.get(Block, prop.block_id)
    if prop.op == "drop":
        return EditPreview(True, f"🗑 Drop “{b.title}” ({fmt_dt(b.start)}). The task stays open.", [], prop)
    if prop.op == "resize":
        errors = planning.check_placement(s, b.start, prop.minutes, ignore_block_id=b.id)
        return EditPreview(not errors, f"↔️ “{b.title}”: {b.minutes} → {prop.minutes} min ({fmt_dt(b.start)})", errors, prop)
    errors = planning.check_placement(s, prop.new_start, b.minutes, ignore_block_id=b.id)
    return EditPreview(not errors, f"➡️ Move “{b.title}”: {fmt_dt(b.start)} → {fmt_dt(prop.new_start)}", errors, prop)


def apply(s: Session, op: str, block_id: int, new_start: datetime | None, minutes: int | None) -> list[str]:
    b = s.get(Block, block_id)
    if b is None:
        return ["Block not found."]
    if op == "drop":
        planning.drop_block(s, block_id)
        return []
    if op == "resize":
        return planning.move_block(s, block_id, b.start, int(minutes))
    return planning.move_block(s, block_id, new_start, b.minutes)
