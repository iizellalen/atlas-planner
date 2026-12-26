"""`atlas quant`: Daily quant rep: one 5-minute question a day, misses come back."""

from __future__ import annotations

from planner import settings
from planner.services import quant


def register(sub) -> None:
    p = sub.add_parser("quant", help="Daily quant rep: one 5-minute question a day, misses come back.")
    acts = p.add_subparsers(dest="action")
    a = acts.add_parser("answer", help="the user's answer: 3/8, 0.375 or 37.5%%")
    a.add_argument("value", nargs="+")
    acts.add_parser("stats", help="score per topic, days this week, what comes back when")


def run(s, a) -> dict:
    if a.action == "stats":
        return {"ok": True, "enabled": settings.get(s, "quant_enabled"), **quant.stats(s)}
    if not settings.get(s, "quant_enabled"):
        if a.action == "answer":
            raise ValueError("the daily quant question is switched off (page /quant)")
        return {"ok": True, "enabled": False}
    rep = quant.current(s)
    if a.action == "answer":
        if rep.correct is not None:
            raise ValueError("today's question is already answered")
        rep = quant.answer(s, rep.id, " ".join(a.value))
    return {"ok": True, "enabled": True, **quant.view(rep)}
