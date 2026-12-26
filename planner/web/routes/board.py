"""Week page JSON endpoints: drag and drop, tray, quick-add, estimates (static/week-board.js).

Every placement goes through services/board.py (one validator). Nothing here approves a week.
"""

from __future__ import annotations

from datetime import date, time

import anyio
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from planner import settings
from planner.models import ChatMessage
from planner.services import assistant, board
from planner.timeutil import day_end, now, today, week_start
from planner.web.deps import db, parse_date, parse_time

router = APIRouter()


def _res(r: board.PlaceResult) -> JSONResponse:
    return JSONResponse({"ok": r.ok, "reason": r.reason, "block_id": r.block_id, "needs_confirm": r.needs_confirm,
                         "state": r.state, "task_id": r.task_id, "minutes": r.minutes})


def _bad(reason: str) -> JSONResponse:
    return JSONResponse({"ok": False, "reason": reason, "block_id": None, "needs_confirm": False, "state": ""})


def _int(v, default: int | None = None, lo: int = 0, hi: int = 24 * 60) -> int | None:
    try:
        return max(lo, min(int(v), hi))
    except (TypeError, ValueError):
        return default


def _slot(data: dict) -> tuple[date | None, date | None, time | None, int | None]:
    ws = parse_date(data.get("ws"))
    return (week_start(ws) if ws else None, parse_date(data.get("day")), parse_time(data.get("start")),
            _int(data.get("minutes"), None, 5, 12 * 60))


async def _json(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


@router.get("/api/week/check")
def api_check(ws: str = "", item: str = "", day: str = "", start: str = "", minutes: int = 0):
    w, d, st, m = _slot({"ws": ws, "day": day, "start": start, "minutes": minutes})
    if not (w and d and st and m):
        return _bad("Pick a day, a time and a duration.")
    with db() as s:
        return _res(board.check_block(s, w, item, d, st, m))


@router.post("/api/week/place")
async def api_place(request: Request):
    data = await _json(request)
    w, d, st, m = _slot(data)
    if not (w and d and st and m):
        return _bad("Pick a day, a time and a duration.")
    with db() as s:
        return _res(board.place_block(s, w, str(data.get("item", "")), d, st, m, confirmed=bool(data.get("confirmed"))))


@router.post("/api/week/unplace")
async def api_unplace(request: Request):
    data = await _json(request)
    with db() as s:
        errors = board.unplace(s, _int(data.get("block_id"), 0, 0, 10**9))
    return _bad("; ".join(errors)) if errors else JSONResponse({"ok": True, "reason": ""})


@router.post("/api/week/quick-add")
async def api_quick_add(request: Request):
    data = await _json(request)
    w, d, st, _ = _slot(data)
    if not (w and d and st):
        return _bad("Pick a day and a time.")
    minutes = _int(data.get("minutes"), None, 5, 12 * 60)
    with db() as s:
        return _res(board.quick_add(s, w, str(data.get("title", "")), str(data.get("category", "other")), minutes, d, st))


@router.post("/api/week/tray-add")
async def api_tray_add(request: Request):
    data = await _json(request)
    w = parse_date(data.get("ws"))
    if w is None:
        return _bad("Unknown week.")
    deadline_day = parse_date(data.get("deadline"))
    deadline = day_end(deadline_day) if deadline_day else None
    with db() as s:
        return _res(board.add_item(
            s, week_start(w), str(data.get("section", "tasks")), str(data.get("title", "")),
            _int(data.get("minutes"), None, 5, 12 * 60), deadline, _int(data.get("priority"), 2, 1, 4),
            parse_date(data.get("day")), parse_time(data.get("start")),
        ))


@router.get("/api/estimate")
def api_estimate(title: str = "", category: str = "other"):
    with db() as s:
        minutes, source = assistant.estimate(s, title[:300], category)
    return {"minutes": minutes, "source": source}


# ---------------------------------------------------------------- planner assistant (corner chat)
def _card(c) -> dict:
    return {"id": c.id, "ok": c.ok, "reason": c.reason, "text": c.text, "why": c.why, "needs_confirm": c.needs_confirm,
            "action": c.action}


@router.post("/api/assistant/chat")
async def api_assistant_chat(request: Request):
    """One message -> a reply + change cards. Never writes anything."""
    data = await _json(request)
    w = parse_date(data.get("ws"))
    history = data.get("history") if isinstance(data.get("history"), list) else []
    chip = data.get("chip") if data.get("chip") in assistant.CHIPS else None
    with db() as s:
        res = assistant.chat(s, week_start(w or today()), str(data.get("message") or "")[:500], history[-12:], chip)
        return {"reply": res.reply, "cards": [_card(c) for c in res.cards], "source": res.source, "notice": res.notice}


def _this_mac(request: Request) -> bool:
    """The Claude chat runs commands on this Mac: only when the app listens on loopback and the
    request comes from this Mac (same rule as the Terminal page, without its token)."""
    from planner.terminal import security

    host = request.client.host if request.client else ""
    origin = request.headers.get("origin") or ""
    origin_ok = not origin or security.is_loopback(security._split_host(origin.split("://", 1)[-1]))
    return security.enabled() and security.is_loopback(host) and origin_ok


class _TurnResponse(StreamingResponse):
    """Closes the turn when the response ends, however it ends: when the user leaves mid-answer the generator would
    otherwise live (claude running, chat marked busy) until Python happens to collect it."""

    def __init__(self, turn, lines, leave):
        super().__init__(lines, media_type="application/x-ndjson")
        self.turn = turn
        self.leave = leave

    async def listen_for_disconnect(self, receive):
        await super().listen_for_disconnect(receive)
        self.leave.stop()  # claude may be silent for minutes: closing the turn alone would wait for it

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(self.turn.close)


@router.post("/api/claude/chat")
async def api_claude_chat(request: Request):
    """One message to Atlas's Claude, streamed back as NDJSON events (text, tool, actions, fallback, error)."""
    import json
    import uuid

    from planner.terminal import chat

    data = await _json(request)
    message = str(data.get("message") or "").strip()
    chip = data.get("chip") if data.get("chip") in assistant.CHIPS else None
    ws = week_start(parse_date(data.get("ws")) or today())
    if not message:
        return JSONResponse({"error": "Empty message."}, status_code=400)
    if len(message) > chat.MAX_MESSAGE:
        return JSONResponse({"error": f"That message is too long (max {chat.MAX_MESSAGE} characters)."}, status_code=413)

    def ndjson(events):
        for ev in events:
            yield json.dumps(ev, ensure_ascii=False, default=str) + "\n"

    if not _this_mac(request):
        saved = bool(chat.ANSWER.search(message))  # the user's Desk answers (from the phone): kept for the next run
        if saved:
            with db() as s:
                s.add(ChatMessage(session_id="desk", role="me", text=message))
        fb = chat._fallback(message, "the Claude chat only runs on this Mac", ws, chip, saved=saved)
        return StreamingResponse(ndjson([fb, {"type": "actions", "items": []}]), media_type="application/x-ndjson")
    with db() as s:
        if not chat.busy_ok(settings.get_kv(s, chat.BUSY_KEY), now()):
            return JSONResponse({"error": "Still answering the last message."}, status_code=409)
        flag = now().isoformat()
        settings.set_kv(s, chat.BUSY_KEY, flag)
    leave = chat.Leave()
    turn = chat.turn(message, uuid.uuid4().hex[:12], ws, chip, flag, leave)
    return _TurnResponse(turn, ndjson(turn), leave)


@router.post("/api/assistant/new")
def api_assistant_new():
    from planner.terminal import chat

    with db() as s:
        settings.set_kv(s, chat.SESSION_KEY, None)
    return {"ok": True}


@router.post("/api/assistant/undo")
async def api_assistant_undo(request: Request):
    from planner.secretary import actions
    from planner.sync import runner

    data = await _json(request)
    try:
        aid = int(data.get("id"))
    except (TypeError, ValueError):
        return {"ok": False}
    with db() as s:
        return {"ok": actions.undo(s, aid, runner.get_store())}


@router.post("/api/assistant/apply")
async def api_assistant_apply(request: Request):
    """You clicked Apply on one card: re-checked, then written (new blocks stay proposed)."""
    data = await _json(request)
    w = parse_date(data.get("ws"))
    action = data.get("action") if isinstance(data.get("action"), dict) else {}
    with db() as s:
        out = assistant.apply(s, week_start(w or today()), action)
    return {"ok": out.ok, "reason": out.reason, "undo": out.undo}
