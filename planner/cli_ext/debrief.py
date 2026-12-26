"""`atlas debrief`: patterns + next fix. `atlas debrief log "Org"`: log a rejection."""

from __future__ import annotations

from datetime import date


def register(sub) -> None:
    from planner.services.debrief import STOPS

    p = sub.add_parser("debrief", help="Rejection debrief: patterns in the applications that said no.")
    lg = p.add_subparsers(dest="debrief_cmd").add_parser("log", help="log a rejection (only when the user asks)")
    lg.add_argument("org")
    lg.add_argument("--programme", default="")
    lg.add_argument("--on", help="YYYY-MM-DD, default today")
    lg.add_argument("--stopped", choices=list(STOPS), default="")
    lg.add_argument("--cv", default="", help="CV version sent")


def run(s, a) -> dict:
    from planner.services import debrief
    from planner.timeutil import now

    if a.debrief_cmd == "log":
        try:
            on = date.fromisoformat(a.on) if a.on else None
        except ValueError:
            raise ValueError("--on must be YYYY-MM-DD.") from None
        app, created = debrief.log_rejection(s, a.org, a.programme, on, a.stopped, a.cv)
        out = {"ok": True, "created": created, "application": {"id": app.id, "org": app.org, "programme": app.programme,
                                                               "stage": app.stage}}
        if app.stage != "rejected":
            out["note"] = "The stage was not changed: the user sets it to rejected on /debrief."
        return out
    data = debrief.rows(s)
    pats = debrief.patterns(data)
    return {"ok": True, "patterns": pats, "next_fix": debrief.next_fix(data, pats, now())}
