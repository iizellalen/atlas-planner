"""App settings stored in the `setting` table, with sensible defaults.

Every setting has a default here, so the app works on a fresh database.
Change them in the Settings page; they're saved as JSON.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from sqlalchemy.orm import Session

from planner.engine.week_templates import DEFAULT_TEMPLATES
from planner.models import Setting

# Weekday keys are strings "0".."6" (Mon..Sun) because JSON keys must be strings.
DEFAULTS: dict[str, Any] = {
    # --- capacity ------------------------------------------------------------
    "daily_cap_min": {"0": 150, "1": 150, "2": 150, "3": 360, "4": 120, "5": 540, "6": 540},
    "buffer_between_min": 10,  # gap between two blocks / around events
    "home_buffer_min": 15,  # breathing time after getting home
    "commute_min": 30,  # last class end -> home
    "max_block_min": 60,
    "min_chunk_min": 20,
    "homework_finish_days_before": 1,  # homework chunks end ≥ 1 day before the deadline
    "homework_time_min": 60,  # daily "Homework time" block (0 = off); the planner picks the time
    "homework_time_days": [0, 1, 2, 3, 4],  # Mon–Fri (weekends: you decide)
    "committed_boost": 1.5,  # score multiplier for this week's "big rocks"
    "replan_min_gain_min": 30,
    # --- start aids (planner/features.py) --------------------------------------
    "earned_enabled": True,  # daily caps follow what the user really finished (services/earned.py)
    "earned_start_min": 60,  # smallest daily study cap while the user restarts
    "earned_grow_at": 0.7,  # done rate that makes the plan grow
    "prove_enabled": True,  # one exam-style question at the start of a revision block
    "avoid_at_carry": 3,  # ask why after this many carries
    "quant_enabled": True,  # one quant question a day
    "lead_min": 15,  # never propose a block that starts in less than this many minutes
    "goal_behind_boost": 1.2,  # score ×this when the task's monthly goal is behind this week
    "auto_task_priority": 3,  # priority (1–4) of tasks the app creates: revision sessions, Homework time
    "weak_topic_gap_factor": 0.7,  # weak topics (confidence 1–2): revision sessions this much closer together
    "general_revision_sessions": {"coef_2_plus": 4, "other": 3},  # exams without topics: general sessions
    "long_tp_min": 150,  # a TP this long (min) = no legs day that day or the day before  # a re-plan only moves an approved block if that gains ≥ this many useful minutes
    # --- routines (fixed, never moved) --------------------------------------
    "wake_time": "07:00",
    "bedtime": {"0": "23:00", "1": "23:00", "2": "23:00", "3": "23:00", "4": "23:30", "5": "23:30", "6": "23:00"},
    "meals": [
        {"title": "Dinner", "days": [0, 1, 2, 3, 4, 5, 6], "start": "19:00", "end": "19:30"},
        {"title": "Lunch + rest", "days": [5, 6], "start": "14:00", "end": "15:30"},
    ],
    # --- revision ------------------------------------------------------------
    "revision_session_min": 45,
    "revision_gap_fraction": 0.15,  # gap between sessions ≈ 15% of days remaining
    "revision_last_days_before": 1,  # last session 1 day before the exam
    "revision_horizon_days": 21,  # don't start revising more than 3 weeks ahead
    # weekly mode (default): every week revises for the next two IEs (exams after that week's Sunday)
    "revision_mode": "weekly",  # 'weekly' | 'spaced' (old: 2–4 spaced sessions per topic + Saturday mixed session)
    "revision_near_weekday_min": 180,  # IE #1 (first exam after this week): minutes on Mon–Fri
    "revision_next_weekday_min": 180,  # IE #2 (the one after): minutes on Mon–Fri
    "revision_weekday_block_min": 90,  # weekday revision block length (60–240)
    "revision_weekend_day_min": 360,  # IE #1: minutes on Saturday AND on Sunday
    "revision_weekend_first_min": 240,  # ... as a first block at revision_weekend_start, the rest after other tasks
    "revision_weekend_start": "10:00",
    "revision_ie_horizon_days": 21,  # IE #2 only if within this many days after this week's Sunday
    # --- gym -----------------------------------------------------------------
    "gym_enabled": True,
    "gym_target_per_week": 3,
    "gym_minutes": 90,  # including changing/travel
    "gym_min_days_between": 1,  # 1 = at least one rest day between sessions when possible
    "gym_bedtime_gap_h": 2,  # never within 2 h of sleep
    "gym_windows": [
        *[{"weekday": d, "start": "12:00", "end": "21:00"} for d in range(5)],
        {"weekday": 5, "start": "09:00", "end": "19:00"},
        {"weekday": 6, "start": "09:00", "end": "18:00"},
    ],
    # --- export / imports ----------------------------------------------------
    "alarm_minutes_before": 10,
    "ade_enabled": True,
    "personal_cal_enabled": True,
    "import_days_back": 7,
    "import_days_ahead": 120,
    # --- notifications (WhatsApp / ntfy; dry-run unless NOTIFY_DRY_RUN=false) --
    "notify_morning": True,
    "morning_brief_time": "07:15",
    "notify_nudges": True,
    "nudge_lead_min": 5,  # nudge N minutes before a block starts
    "notify_debrief": True,
    "debrief_time": "22:15",
    # --- Phase 2: planning rules ---------------------------------------------------
    "week_templates": DEFAULT_TEMPLATES,  # normal / exam / holiday overrides
    "crunch_enabled": True,  # 5 days before an exam: revision first, backlog + low-priority courses pause
    "gap_finder": True,  # free gaps between classes -> on-campus blocks
    "gap_min_min": 90,
    "library_suggest": True,  # early-finish days: 1 h at the library after the last class
    "library_until": "16:00",
    "study_after_gym": True,  # a study window right after each gym session
    "wind_down_min": 30,  # no study in the 30 min before bedtime
    "sleep_backward": True,  # bedtime counted back from tomorrow's first class
    "sleep_hours": 8.0,
    "morning_routine_min": 45,
    "gym_splits": ["Push", "Pull", "Legs"],  # [] = no splits
    "interleave": True,  # weekend session mixing problems from all topics of an exam
    "max_active_courses": 2,
    "commitment_reason_required": True,  # skipping a big-rock block needs a written reason
    # target share of study time per category (Sunday review: hours vs goals)
    "goal_split": {"homework": 35, "revision": 25, "course": 15, "project": 10, "backlog": 10, "admin": 5},
    # --- Phase 2: Apple Reminders / Calendar (EventKit, Mac only) ------------------
    "apple_enabled": False,
    "apple_mode": "reminders",  # 'reminders' | 'calendar' | 'both'
    "apple_list_name": "Atlas",  # the app's own Reminders list / calendar (Apple page)
    "apple_archive_name": "Atlas archive",
    # lists / calendars from before the rename: still the app's own (never shown as "your new reminders")
    "apple_old_list_names": ["Plannner", "Plannner archive", "Planner", "Planner archive"],
    "apple_busy_calendars": [],  # names of your Apple calendars that count as busy time
    "apple_inbox_lists": [],  # Reminders lists shown in the Inbox ([] = all except the app's own lists)
    # --- Phase 3: secretary ------------------------------------------------------
    "autonomy_level": 1,  # 0 = ask for everything, 1 = small stuff automatic (logged, undoable)
    "ade_refresh_hours": 2,  # re-import ADE this often (change alerts)
    "ade_alert_days": 14,  # only alert about changes in the next N days
    "moodle_enabled": True,
    "morning_mode": "auto",  # 'auto' = 45 min before the first class (or 07:30), or a fixed "HH:MM" in morning_brief_time
    "morning_before_class_min": 45,
    "notify_afternoon": True,
    "afternoon_time": "16:45",
    "email_enabled": True,
    "email_allow": ["insa-lyon.fr"],  # senders / domains that get triaged (others are ignored)
    "email_days": 2,
    # per mailbox, by label: {"on", "allow", "keywords", "days", "passes", "claude_reads": "all"|"picked"};
    # see services/emails.account_settings. Every mail is read; "allow" only decides what shows in the Inbox.
    "email_accounts": {},
    "email_claude_blocked_senders": [],
    "newsletter_senders": {},  # the user's corrections: address -> tech|trading|jobs|other or "not" (beats the auto rule)
    # --- tech brief (claude -p with WebSearch / WebFetch, planner/terminal/brief.py) ---
    "brief_enabled": True,
    "brief_daily_time": "07:00",  # caught up after sleep until 13:00
    "brief_weekly_day": "sun",
    "brief_weekly_time": "18:00",  # caught up until Monday 12:00
    "brief_notify": False,  # one line "Your tech brief is ready" through the notify router
    # --- markets crunch (claude -p, no tools; planner/terminal/crunch.py, feeds in config/newsletters.yaml) ---
    "markets_enabled": True,
    "markets_daily_time": "06:45",  # caught up after sleep until 13:00
    "markets_weekly_day": "sun",
    "markets_weekly_time": "18:00",  # caught up until Monday 12:00
    "markets_budget_kb": 60,  # input size for a daily run (weekly: x2)
    "markets_feeds": True,  # include the free RSS feeds
    "markets_feeds_off": [],  # feed names the user switched off
    # --- Jobs tab (claude -p with web search; planner/terminal/jobs.py) ---
    "jobs_enabled": True,  # saved searches rerun every night
    "jobs_night_time": "03:00",  # caught up after sleep until 07:00
    "jobs_max_per_night": 3,
    "jobs_locations": ["Anywhere", "Lyon", "Paris", "Rest of France", "London", "Europe", "Remote"],
    "jobs_types": ["Any", "Spring insight / discovery week", "Summer internship 2027", "Off-cycle internship",
                   "Stage ouvrier / 1st-job internship", "Graduate program"],
    "jobs_weights": {"deadline": 30, "fit": 30, "prestige": 25, "eligibility": 10, "freshness": 5},
    "jobs_cv_path": "",  # a PDF, for `atlas jobs profile build`
    "jobs_linkedin_pdf_path": "",  # LinkedIn → Profile → More → Save to PDF
    # --- Atlas's Claude (claude CLI on the user's Pro plan): thinking runs + chat ---
    "think_enabled": True,
    "think_times": ["07:15", "19:00"],  # twice a day
    "think_weekly": "Sun 18:30",  # the weekly planning run (replaces that day's evening run)
    "claude_model": "sonnet",  # thinking runs and the chat
    "think_timeout_s": 360,  # lowercase addresses: Claude never reads their mails
    "email_llm": False,  # allow sending subject + first 1000 chars to the LLM for a summary
    "reminder_auto_alarms": True,  # level 1: add alarms to your new reminders by type
    "reminder_lists_by_type": {},  # e.g. {"errand": "Errands", "study": "School"} — level 1 moves new reminders
    "llm_explain_week": True,
    # --- planner assistant (corner chat on every page; provider = LLM_PROVIDER in .env) ---
    "assistant_enabled": True,
    "assistant_ai_estimates": True,  # durations left empty: ask the AI (heuristic if off / failing)
    "assistant_max_actions": 6,  # change cards per answer
    # model per provider (checked on the official free-tier docs 2026-11-30); LLM_MODEL in .env overrides
    "llm_models": {"gemini": "gemini-3.5-flash-lite", "groq": "openai/gpt-oss-20b", "ollama": "llama3.2:3b"},
    "llm_ollama_fallback": False,  # hosted AI fails / rate-limited -> try Ollama on this Mac, then the heuristic
    # --- Phase 4: extras ---------------------------------------------------------
    "grade_weak_below": 10.0,  # average /20 under this -> that subject's tasks get ×1.25
    "travel_days": [],  # "YYYY-MM-DD" trip days: light plan, no gym
    "travel_cap_min": 30,
    "leisure_earn_pct": 50,  # each started block earns this % of its minutes as guilt-free leisure
    "rewards": [],  # temptation bundle: shown "unlocked" in gym blocks, rotating
    "commute_ideas": ["Flashcards", "A podcast", "Rewatch a lecture clip"],
    "body_double_url": "",  # study stream / call link shown on hard blocks
    "place_travel_min": {},  # leave-by alerts: {"location keyword": minutes of travel}
    "codeforces_handle": "",
    "github_repos": [],  # ["owner/repo"]: commits mark "project" blocks done
    "accountability_enabled": False,  # Sunday 20:00 summary to DISCORD_WEBHOOK_URL
    "waiting_nudge_days": 4,
    "auto_rules": [],  # autonomy level 2: action kinds you made fully automatic
    # --- Phase 5 -------------------------------------------------------------------
    "solver": "greedy",  # 'greedy' | 'cpsat' (OR-Tools; falls back to greedy if missing or no better)
    "late_after": "21:30",  # CP-SAT avoids starting blocks after this
    "anki_enabled": False,  # AnkiConnect on this Mac (Anki must be open)
    "anki_due_threshold": 50,  # this many due cards -> an "Anki reviews" task for today
    "hevy_enabled": False,  # needs HEVY_API_KEY (Hevy Pro): a logged workout proposes "gym done"
    # --- Addendum 3 Step B: other apps (read-only; also off while their path in .env is empty) ---
    "nextup_enabled": True,
    "garmin_enabled": True,
    # Garmin readiness thresholds (PROVISIONAL, the Garmin dashboard's defaults): z vs your 28-day baseline
    "readiness_z_amber": 0.75,
    "readiness_z_red": 1.5,
    "readiness_lighter_at": "red",
    "resources_enabled": True,
    "flights_enabled": True,
    "flight_airport_min": 120,  # time at the airport before a flight (leave-by = this + ground time)
    # Resources tags (as the app stores them: lower case, spaces -> "-") that make an item a task proposal
    "resources_action_tags": ["watch", "apply", "practice", "workout", "try-this-workout"],  # 'red' | 'amber' (amber or red) | 'never': the Desk proposes a lighter day
}

DEFAULT_ENERGY_WINDOWS: list[tuple[int, str, str, str]] = [
    # weekday, start, end, level
    *[(d, "17:30", "19:00", "low") for d in range(5)],
    *[(d, "19:30", "22:30", "medium") for d in range(5)],
    (5, "09:30", "12:30", "high"),
    (5, "14:00", "18:00", "medium"),
    (6, "10:00", "12:00", "medium"),
    (6, "14:00", "17:30", "medium"),
]


def get(s: Session, key: str) -> Any:
    """Read a setting (falls back to its default)."""
    row = s.get(Setting, key)
    if row is not None:
        return row.value
    if key not in DEFAULTS:
        raise KeyError(f"Unknown setting {key!r}")
    return deepcopy(DEFAULTS[key])


def set_(s: Session, key: str, value: Any) -> None:
    """Write a setting."""
    row = s.get(Setting, key)
    if row is None:
        s.add(Setting(key=key, value=value))
    else:
        row.value = value


def get_kv(s: Session, key: str, default: Any = None) -> Any:
    """Free-form app state (not user settings), e.g. last proposal warnings."""
    row = s.get(Setting, f"kv:{key}")
    return default if row is None else row.value


def set_kv(s: Session, key: str, value: Any) -> None:
    set_(s, f"kv:{key}", value)


def get_all(s: Session) -> dict[str, Any]:
    return {k: get(s, k) for k in DEFAULTS}


def per_weekday(value: dict, weekday: int, default: Any = None) -> Any:
    """Read a {"0": x, ...} setting for a weekday."""
    return value.get(str(weekday), default)
