"""AI coach: answers questions like "why do I keep skipping physics?" from YOUR logged data.

Python builds the facts (last 8 weeks of check-ins). The optional LLM may only talk
about those facts (any number it writes must appear in them); without an LLM you get
the facts themselves for the subject you asked about.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from planner.llm.adapter import ask_text, enabled
from planner.llm.features import SYSTEM, _norm
from planner.models import Block
from planner.timeutil import now, to_local

WEEKS = 8


@dataclass
class Group:
    name: str
    results: Counter = field(default_factory=Counter)
    hours: Counter = field(default_factory=Counter)  # local start hour of missed blocks
    reasons: Counter = field(default_factory=Counter)

    @property
    def checked(self) -> int:
        return sum(self.results.values())

    def facts(self) -> list[str]:
        r = self.results
        started = r["done"] + r["half"]
        out = [f"{self.name}: {self.checked} blocks checked in, {r['done']} done, {r['half']} half, "
               f"{r['missed']} not done ({round(100 * started / self.checked)}% started)."]
        if self.hours:
            h, n = self.hours.most_common(1)[0]
            out.append(f"{self.name}: most skipped blocks start around {h}:00 ({n} of {r['missed']}).")
        if self.reasons:
            out.append(f"{self.name}: reasons you gave: " + "; ".join(f"“{t}” ×{n}" for t, n in self.reasons.most_common(3)) + ".")
        return out


def groups(s: Session, now_dt: datetime) -> dict[str, Group]:
    """Check-ins of the last 8 weeks, by subject (or category when there's no subject)."""
    q = select(Block).where(Block.result.is_not(None), Block.start >= now_dt - timedelta(weeks=WEEKS))
    out: dict[str, Group] = defaultdict(lambda: Group(""))
    for b in s.scalars(q):
        name = b.task.subject or b.kind
        g = out[name]
        g.name = name
        g.results[b.result] += 1
        if b.result == "missed":
            g.hours[to_local(b.start).hour] += 1
            why = (b.skip_reason or b.check_in_response or "").strip()
            if why:
                g.reasons[why[:60]] += 1
    return dict(out)


def answer(s: Session, question: str, now_dt: datetime | None = None) -> tuple[list[str], bool]:
    """(lines, from_llm)."""
    gs = groups(s, now_dt or now())
    if not gs:
        return ["No check-ins in the last 8 weeks yet: do a few night check-ins and ask again."], False
    q = _norm(question)
    asked = [g for name, g in gs.items() if _norm(name) and _norm(name) in q]
    # nothing named -> the 3 subjects you start least
    chosen = asked or sorted(gs.values(), key=lambda g: (g.results["done"] + g.results["half"]) / g.checked)[:3]
    facts = [f for g in chosen for f in g.facts()]
    if enabled():
        text = ask_text(f"My question: {question}\nFacts from my own planner:\n" + "\n".join(f"- {f}" for f in facts)
                        + "\nAnswer in at most 5 short lines, using only these facts, and end with one small thing to try.",
                        SYSTEM)
        if text:
            lines = [ln.strip(" -•*") for ln in text.splitlines() if ln.strip(" -•*")][:5]
            allowed = set(re.findall(r"\d+", " ".join(facts)))
            if lines and set(re.findall(r"\d+", " ".join(lines))) <= allowed:
                return lines, True
    return facts, False
