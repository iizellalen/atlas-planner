"""`atlas earned`: A plan that earns its size: daily caps follow what the user really finishes."""

from __future__ import annotations


def register(sub) -> None:
    p = sub.add_parser("earned", help="A plan that earns its size: daily caps follow what the user really finishes.")
    p.add_argument("action", nargs="?", choices=["show", "full-week", "set-min"], default="show",
                   help="full-week: plan this week with the user's full daily limits; set-min 120: smallest day (only when the user asks)")
    p.add_argument("minutes", nargs="?", type=int, help="set-min: minutes a day")
    p.add_argument("--off", action="store_true", help="full-week: back to the earned size")
    p.add_argument("--next", action="store_true", help="full-week: next week instead of this one")


def run(s, a) -> dict:
    from planner.engine.earned import WEEK
    from planner.services import earned
    from planner.timeutil import today, week_start

    if a.action == "full-week":
        ws = week_start(today()) + (WEEK if a.next else 0 * WEEK)
        earned.set_full_week(s, ws, not a.off)
        return {"ok": True, "week": ws.isoformat(), "full_week": not a.off,
                "note": "Counts the next time that week is planned or re-planned."}
    if a.action == "set-min":
        if a.minutes is None:
            raise ValueError("Say how many minutes: atlas earned set-min 120")
        earned.set_min(s, a.minutes)
    e = earned.status(s)
    return {"ok": True, "enabled": e["enabled"], "today_min": e["today_min"],
            "earned_daily_min": e["level"], "minimum": e["min"], "why": e["why"],
            "next_week_daily_min": e["next_level"], "full_this_week": e["full_this_week"],
            "full_next_week": e["full_next_week"],
            "weeks": [{"week": w["week"].isoformat(), "checked_in": w["ev"].checked, "finished": w["ev"].finished,
                       "planned_min": w["ev"].planned_min, "done_min": w["ev"].done_min,
                       "done_rate": round(w["ev"].rate, 2)}
                      for w in e["weeks"]]}
