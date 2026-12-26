"""Garmin dashboard -> Atlas (read-only; nothing is ever written to garmin.db).

Readiness is the Garmin dashboard's own documented rule (its docs/metrics.md#readiness and
metrics.readiness), copied factor by factor WITHOUT the "yesterday's load" factor (that needs the
dashboard's TRIMP load code). Thresholds are PROVISIONAL and yours to change (Extras page).
Each read saves a snapshot (settings kv "garmin_status"); a failed read keeps the last good one.
"""

from __future__ import annotations

import statistics
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from planner import config, settings
from planner.ingest.garmin import GarminError, read
from planner.timeutil import local_dt, now, today

DASHBOARD_URL = "http://localhost:8501"
NON_TRAINING_SPORTS = {"breathwork", "meditation"}  # Garmin metrics.py
STRENGTH_SPORTS = {"strength_training"}
BASELINE_DAYS, MIN_BASELINE_N = 28, 14
_RANK = {"green": 0, "amber": 1, "red": 2}


# ---------------------------------------------------------------- readiness (Garmin's rule, minus load)
def baseline(values: dict[date, float], as_of: date) -> dict | None:
    """Mean and SD (ddof 1) of the 28 days BEFORE as_of (as_of excluded); needs >= 14 values."""
    w = [v for d, v in values.items() if as_of - timedelta(days=BASELINE_DAYS) <= d < as_of and v is not None]
    if len(w) < MIN_BASELINE_N:
        return None
    return {"mean": statistics.fmean(w), "sd": statistics.stdev(w)}


def zscore(value, base: dict | None) -> float | None:
    if value is None or base is None or not base["sd"]:
        return None
    return (float(value) - base["mean"]) / base["sd"]


def _z_level(z: float | None, bad_direction: int, amber: float, red: float) -> str:
    if z is None:
        return "unknown"
    zz = z * bad_direction
    return "red" if zz >= red else "amber" if zz >= amber else "green"


def readiness(rows: list[dict], as_of: date, amber: float = 0.75, red: float = 1.5) -> dict:
    """{"verdict": green|amber|red|unknown, "line": ..., "factors": [{name, level, detail}]}."""
    by_day = {date.fromisoformat(r["date"]): r for r in rows}
    row = by_day.get(as_of, {})
    hrv, rhr = row.get("hrv_last_night_ms"), row.get("resting_hr")
    hb = baseline({d: r["hrv_last_night_ms"] for d, r in by_day.items()}, as_of)
    rb = baseline({d: r["resting_hr"] for d, r in by_day.items()}, as_of)
    f = []
    z = zscore(hrv, hb)
    f.append(("HRV", _z_level(z, -1, amber, red), "no HRV or < 14 baseline nights" if z is None else
              f"{hrv:.0f} ms vs your 28-d {hb['mean']:.0f} ± {hb['sd']:.0f} (z {z:+.1f})"))
    z = zscore(rhr, rb)
    f.append(("Resting HR", _z_level(z, +1, amber, red), "no resting HR or < 14 baseline days" if z is None else
              f"{rhr:.0f} bpm vs your 28-d {rb['mean']:.0f} ± {rb['sd']:.1f} (z {z:+.1f})"))
    q = (row.get("sleep_quality") or "").upper()
    lvl = {"POOR": "red", "FAIR": "amber", "GOOD": "green", "EXCELLENT": "green"}.get(q, "unknown")
    score = row.get("sleep_score")
    f.append(("Sleep", lvl, "no sleep score" if lvl == "unknown" else
              f"score {score:.0f} ({q.title()}, Garmin's rating)" if score is not None else f"{q.title()} (Garmin's rating)"))
    factors = [{"name": n, "level": lv, "detail": d} for n, lv, d in f]
    known = [x for x in factors if x["level"] != "unknown"]
    if len(known) < 2:
        return {"verdict": "unknown", "factors": factors,
                "line": "Not enough data for a verdict (need at least 2 of HRV, resting HR, sleep)."}
    reds = [x for x in known if x["level"] == "red"]
    ambers = [x for x in known if x["level"] == "amber"]
    verdict = "red" if reds or len(ambers) >= 2 else "amber" if ambers else "green"
    worst = max(known, key=lambda x: _RANK[x["level"]])  # first of the worst, like Garmin's sorted()[0]
    if verdict == "green":
        line = "All known signals are within your normal range" + (
            f" ({len(factors) - len(known)} unknown)." if len(known) < len(factors) else ".")
    else:
        others = [x["name"] for x in reds + ambers if x is not worst]
        line = f"{worst['name']}: {worst['detail']}" + (f"; also {', '.join(others)}" if others else "")
    return {"verdict": verdict, "line": line, "factors": factors}


# ---------------------------------------------------------------- reading
def _snapshot(s: Session, data: dict, d: date) -> dict:
    row = next((r for r in data["wellness"] if r["date"] == d.isoformat()), None)
    acts = []
    for a in data["activities"]:
        if a["sport"] in NON_TRAINING_SPORTS:
            continue
        t = datetime.fromisoformat(a["start_time"])
        start = local_dt(t.date(), t.time())
        acts.append([start.isoformat(), (start + timedelta(seconds=a["duration_s"] or 0)).isoformat(), a["sport"],
                     (a["title"] or a["sport"])[:80]])
    return {"day": d.isoformat(), "has_today": row is not None, "activities": acts,
            "sleep_score": row and row["sleep_score"], "sleep_quality": row and row["sleep_quality"],
            "body_battery": row and row["body_battery_latest"],
            "readiness": readiness(data["wellness"], d, float(settings.get(s, "readiness_z_amber")),
                                   float(settings.get(s, "readiness_z_red")))}


def sync(s: Session, data: dict | None = None) -> str:
    """One read of garmin.db. Never raises: a bad read is ❌ on the Desk and the last good snapshot stays."""
    d = today()
    prev = settings.get_kv(s, "garmin_status", None) or {}
    try:
        data = data if data is not None else read(config.garmin_db_path(), d)
        snap = _snapshot(s, data, d)
    except (GarminError, ValueError, KeyError, TypeError) as exc:
        settings.set_kv(s, "garmin_status", {**prev, "at": now().isoformat(), "ok": False, "msg": str(exc)[:120]})
        return f"garmin: ❌ {exc}"
    r = snap["readiness"]
    msg = (f"readiness {r['verdict']} (provisional)" if snap["has_today"] else "no data for today yet") + \
        f", {len(snap['activities'])} workout(s) in 14 d"
    settings.set_kv(s, "garmin_status", {"at": now().isoformat(), "ok": True, "msg": msg, **snap})
    return f"garmin: {msg}"


def _on(s: Session) -> bool:
    return bool(config.garmin_db_path() and settings.get(s, "garmin_enabled"))


def snapshot(s: Session) -> dict:
    return (settings.get_kv(s, "garmin_status", None) or {}) if _on(s) else {}


def today_info(s: Session) -> dict | None:
    """Today's sleep / body battery / readiness, or None (off, not read today, or no data for today yet)."""
    snap = snapshot(s)
    return snap if snap.get("day") == today().isoformat() and snap.get("has_today") else None


def lighter_day(s: Session) -> str | None:
    """The Desk line proposing a lighter day, when readiness reaches your level (default: red)."""
    info = today_info(s)
    at = settings.get(s, "readiness_lighter_at")
    if not info or at == "never":
        return None
    v = info["readiness"]["verdict"]
    if v == "red" or (v == "amber" and at == "amber"):
        return f"Readiness {v} (provisional, load not counted): {info['readiness']['line']}. Lighter day?"
    return None


def brief_line(s: Session) -> str | None:
    info = today_info(s)
    if not info:
        return None
    r = info["readiness"]
    dot = {"green": "🟢", "amber": "🟠", "red": "🔴"}.get(r["verdict"], "⚪")
    sleep = f"sleep {info['sleep_score']:.0f}" if info["sleep_score"] is not None else "sleep ?"
    if info["sleep_quality"]:
        sleep += f" ({str(info['sleep_quality']).title()})"
    bb = f"body battery {info['body_battery']:.0f}" if info["body_battery"] is not None else "body battery ?"
    return f"{dot} Garmin: {sleep} · {bb} · readiness {r['verdict']} (provisional, load not counted) · {DASHBOARD_URL}"


def _acts(s: Session) -> list[tuple[datetime, datetime, str]]:
    return [(datetime.fromisoformat(a), datetime.fromisoformat(b), sport) for a, b, sport, _ in snapshot(s).get("activities", [])]


def workout_times(s: Session, since: datetime) -> list[datetime]:
    """Start and end of each Garmin workout (strength or cardio) since `since`: matched against gym blocks."""
    return [t for a, b, _ in _acts(s) for t in (a, b) if t >= since]


def week_gym(s: Session, ws: date) -> dict | None:
    """Gym sessions done in the week starting `ws` (Garmin strength activities) vs your target."""
    if not snapshot(s):
        return None
    lo, hi = local_dt(ws, datetime.min.time()), local_dt(ws + timedelta(days=7), datetime.min.time())
    week = [sport for a, _, sport in _acts(s) if lo <= a < hi]
    strength = sum(1 for x in week if x in STRENGTH_SPORTS)
    return {"strength": strength, "other": len(week) - strength, "target": int(settings.get(s, "gym_target_per_week"))}
