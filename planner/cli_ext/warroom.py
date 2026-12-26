"""`atlas warroom`: Exam war room: every coming exam on one page."""

from __future__ import annotations

from planner.services import warroom


def register(sub) -> None:
    p = sub.add_parser("warroom", help="Exam war room: every coming exam on one page.")
    act = p.add_subparsers(dest="action")
    ap = act.add_parser("add-paper", help='add a past paper: add-paper EXAM_ID "Physique 2025" [--link URL]')
    ap.add_argument("exam_id", type=int)
    ap.add_argument("title")
    ap.add_argument("--link", default="", help="http(s) link")
    pd = act.add_parser("paper-done", help="mark a past paper as done: paper-done ID [--score 12.5]")
    pd.add_argument("id", type=int)
    pd.add_argument("--score", help="out of 20")


def run(s, a) -> dict:
    action = getattr(a, "action", None)
    if action == "add-paper":
        return {"ok": True, "paper": warroom.paper_json(warroom.add_paper(s, a.exam_id, a.title, a.link))}
    if action == "paper-done":
        return {"ok": True, "paper": warroom.paper_json(warroom.paper_done(s, a.id, warroom.parse_score(a.score)))}
    return warroom.summary(s)
