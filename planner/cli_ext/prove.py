"""`atlas prove`: Prove-it blocks: a revision block opens with one exam-style question."""

from __future__ import annotations

from planner.models import Exam, Proof
from planner.services import prove


def register(sub) -> None:
    p = sub.add_parser("prove", help="list | show: the exam-style questions of the user's revision blocks (read only)"
                       ).add_subparsers(dest="action", required=True)
    ls = p.add_parser("list", help="past questions with their verdict, newest first")
    ls.add_argument("--exam", type=int, help="only this exam id")
    sh = p.add_parser("show", help="one question in full; the solution only once the user has answered")
    sh.add_argument("id", type=int)


def run(s, a) -> dict:
    if a.action == "show":
        p = s.get(Proof, a.id)
        if p is None:
            raise ValueError(f"No proof with id {a.id}.")
        sol = prove.solution(p)
        return {"ok": True, **_row(s, p), "question": p.question, "answer": p.answer, "feedback": p.feedback,
                "solution": sol, **({"note": "Solution hidden until the user has answered."} if sol is None else {}),
                "confidence_before": p.confidence_before, "confidence_after": p.confidence_after}
    if a.exam is not None and s.get(Exam, a.exam) is None:
        raise ValueError(f"No exam with id {a.exam}.")
    return {"ok": True, "proofs": [{**_row(s, p), "question": p.question[:140]} for p in prove.history(s, a.exam)]}


def _row(s, p: Proof) -> dict:
    exam, topic = prove.names(s, p)
    return {"id": p.id, "block_id": p.block_id, "exam_id": p.exam_id, "exam": exam, "topic": topic, "at": p.created_at,
            "status": prove.state(p), "source": p.source, "verdict": p.verdict or None}
