"""Flight finder -> Atlas (read-only; nothing is ever written to flightfinder.sqlite).

A saved journey you have booked (at least one segment marked "Already purchased") with a flight still
ahead -> a Desk proposal "✈️ Trip … : travel mode those days + leave-by alerts?". Yes (always asked):
- its days are added to travel mode (light plan, no gym; Extras → travel days),
- each flight becomes a fixed event (busy time), and the leave-by alert fires before it:
  ground time to the airport (from the journey) + `flight_airport_min` (default 120) at the airport.
Undo (Desk / Secretary) removes exactly what was added.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from planner import config, settings
from planner.ingest.flights import FlightsError, read
from planner.models import Event
from planner.secretary import actions
from planner.timeutil import fmt_dt, local_date, local_dt, now, to_utc

LEAVE = "leave_min:"  # Event.description of a flight event: minutes to leave before departure


def _at(v: str) -> datetime:
    """Flight finder's local time at the airport -> aware UTC."""
    d = datetime.fromisoformat(v)
    # shortcut: a naive time is read as Paris time, so a return flight from another time zone is off by the
    # difference (dates stay right); upgrade by reading the airport's tz if flight finder ever stores one
    return to_utc(d) if d.tzinfo else local_dt(d.date(), d.time())


def trips(journeys: list[dict], now_dt: datetime) -> list[dict]:
    out = []
    for j in journeys:
        p = j["payload"]
        if not any((v or {}).get("status") == "purchased" for v in (p.get("segments") or {}).values()):
            continue  # shortcut: only booked journeys; a saved search you're still comparing is never proposed
        slices = sorted((sl for o in p.get("offers") or [] for sl in o.get("slices") or []), key=lambda x: _at(x["dep_local"]))
        if not slices:
            continue
        ground = {_at(leg["at"]): (leg.get("option") or {}).get("minutes")
                  for leg in p.get("legs") or [] if leg.get("side") == "a" and leg.get("at")}
        flights = [{"title": f"✈️ {sl['origin']}→{sl['destination']}", "airport": sl["origin"],
                    "start": _at(sl["dep_local"]).isoformat(), "end": _at(sl["arr_local"]).isoformat(),
                    "ground_min": int(ground.get(_at(sl["dep_local"])) or 0)} for sl in slices]
        if datetime.fromisoformat(flights[-1]["end"]) < now_dt:
            continue  # trip already over
        first, last = local_date(_at(slices[0]["dep_local"])), local_date(_at(slices[-1]["arr_local"]))
        days = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)][:60]
        out.append({"sid": j["id"], "name": j["name"][:80], "days": days, "flights": flights})
    return out


def sync(s: Session) -> str:
    """One read. Never raises."""
    try:
        found = trips(read(config.flights_db_path()), now())
    except (FlightsError, ValueError, KeyError, TypeError) as exc:
        settings.set_kv(s, "flights_status", {"at": now().isoformat(), "ok": False, "msg": str(exc)[:120]})
        return f"flights: ❌ {exc}"
    new = 0
    for t in found:
        route = " · ".join(f["title"][2:] for f in t["flights"])
        when = date.fromisoformat(t["days"][0]).strftime("%d/%m") + (
            f"–{date.fromisoformat(t['days'][-1]).strftime('%d/%m')}" if len(t["days"]) > 1 else "")
        title = (f"✈️ Trip {when} ({route}, “{t['name']}”): travel mode those days + a leave-by alert before "
                 f"{'each flight' if len(t['flights']) > 1 else 'the flight'} ({fmt_dt(datetime.fromisoformat(t['flights'][0]['start']))})?")
        if actions.act(s, "trip", title, t, key=f"trip:{t['sid']}:{t['flights'][0]['start']}"):
            new += 1
    msg = f"{len(found)} booked trip(s) ahead, {new} new proposal(s)"
    settings.set_kv(s, "flights_status", {"at": now().isoformat(), "ok": True, "msg": msg})
    return f"flights: {msg}"


def leave_minutes(e: Event) -> int | None:
    """Minutes before a flight event to leave (None for any other event)."""
    if e.source != "flight" or not e.description.startswith(LEAVE):
        return None
    return int(e.description[len(LEAVE):])
