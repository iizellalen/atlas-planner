"""Atlas — a personal approve-first week planner & secretary.

Package layout (short version):
- planner.engine   : PURE planning logic (no database, no web) -> easy to test
- planner.services : glue between the database and the engine
- planner.ingest   : reading calendars (ADE, personal ICS)
- planner.export   : writing .ics files
- planner.web      : the FastAPI web app (pages, login, PWA)
- planner.notify   : one notification interface (WhatsApp via CallMeBot, ntfy)
- planner.jobs     : background job + catch-up rules (briefs, nudges, debrief)
- planner.apple    : the ONLY Mac-specific code (launchd now, EventKit in Phase 2)
"""

__version__ = "0.1.5"
