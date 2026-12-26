"""Terminal page: the real `claude` CLI in the Atlas folder, in the browser (xterm.js).

GET  /terminal          the page (the token is only put in the page for a browser on this Mac)
WS   /ws/terminal       the pty bridge (planner/terminal/bridge.py)
POST /api/claude/run    `claude -p` for buttons ("Re-plan now", debriefs); JSON in / out

The WS and API routes are only registered when the app listens on loopback, and every
call is checked again (planner/terminal/security.py): this Mac + Origin + token.

WebSocket messages (JSON text frames)
  browser -> server: {"type": "hello", "session": id|null, "mode": "attach"|"restart"|"continue", "cols", "rows"}
                     {"type": "input", "data": "..."} · {"type": "resize", "cols", "rows"} · {"type": "kill"}
  server -> browser: {"type": "session", "id", "resumed"} · {"type": "output", "data"} · {"type": "exit", "code"}
                     {"type": "missing", "message"} (claude not installed) · {"type": "error", "message"}
                     {"type": "taken"} (opened in another tab)
"""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse

from planner.terminal import bridge, run, security
from planner.terminal.claude import INSTALL_HELP, find_claude
from planner.web import auth
from planner.web.deps import render

router = APIRouter()  # the page: always there (it explains when the terminal is off)
api = APIRouter()  # WS + API: registered only when security.enabled()
MAX_INPUT = 65536
_run_lock = asyncio.Lock()


@router.get("/terminal", response_class=HTMLResponse)
def terminal_page(request: Request):
    on, local = security.enabled(), auth.is_local_request(request)
    resp = render(request, "terminal.html", on=on, local=local, token=security.token() if on and local else "",
                  claude=bool(find_claude()), install_help=INSTALL_HELP, debriefs=run.latest_debriefs())
    resp.headers["Cache-Control"] = "no-store"
    return resp


@api.websocket("/ws/terminal")
async def terminal_ws(ws: WebSocket):
    why = security.refuse_reason(ws.scope, ws.headers, origin_required=True, given_token=security.ws_token(ws.scope))
    if why:
        print(f"terminal: refused ({why}) from {ws.client}")
        await ws.close(code=1008)  # before accept: the browser gets HTTP 403
        return
    await ws.accept(subprotocol=security.SUBPROTOCOL)
    try:
        hello = json.loads(await asyncio.wait_for(ws.receive_text(), 15))
    except (asyncio.TimeoutError, ValueError, WebSocketDisconnect):
        await _close(ws)
        return
    mode, cols, rows = hello.get("mode", "attach"), hello.get("cols", 80), hello.get("rows", 24)
    sess = bridge.get(hello.get("session"))
    if sess and mode in ("restart", "continue"):
        sess.kill()
        sess = None
    if sess is None:
        argv = bridge.claude_argv("continue" if mode == "continue" else "new")
        if argv is None:
            await ws.send_json({"type": "missing", "message": INSTALL_HELP})
            await _close(ws)
            return
        try:
            sess = bridge.spawn(argv, cols, rows)
        except (RuntimeError, OSError) as exc:
            await ws.send_json({"type": "error", "message": str(exc)})
            await _close(ws)
            return
    q, replay = sess.attach()
    await ws.send_json({"type": "session", "id": sess.id, "resumed": bool(replay)})
    if replay:
        await ws.send_json({"type": "output", "data": replay})
    sess.resize(cols, rows)

    async def pump():
        while True:
            item = await q.get()
            if item is None:
                await ws.send_json({"type": "exit", "code": sess.exit_code})
                return
            if item == bridge._TAKEN:
                await ws.send_json({"type": "taken"})
                return
            await ws.send_json({"type": "output", "data": item})

    async def receive():
        while True:
            try:
                msg = json.loads(await ws.receive_text())
            except ValueError:
                continue
            kind = msg.get("type")
            if kind == "input" and isinstance(msg.get("data"), str) and len(msg["data"]) <= MAX_INPUT:
                await asyncio.to_thread(sess.write, msg["data"])
            elif kind == "resize":
                sess.resize(msg.get("cols"), msg.get("rows"))
            elif kind == "kill":
                sess.kill()

    tasks = [asyncio.create_task(pump()), asyncio.create_task(receive())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:  # no await before detach: it must also run when this handler is cancelled
        sess.detach(q)  # the process waits GRACE_S for a reconnect, then ends
        for t in tasks:
            t.cancel()
            t.add_done_callback(_quiet)
    await _close(ws)


def _quiet(task: asyncio.Task) -> None:
    """A socket that went away ends its task with an error: expected, don't log it."""
    if not task.cancelled():
        task.exception()


async def _close(ws: WebSocket) -> None:
    try:
        await ws.close()
    except RuntimeError:
        pass  # already closed


@api.post("/api/claude/run")
async def claude_run(request: Request):
    """{"action": "replan"|"morning"|"afternoon"|"night"} or {"prompt": "..."}; header X-Atlas-Token."""
    why = security.refuse_reason(request.scope, request.headers, origin_required=False,
                                 given_token=request.headers.get("x-atlas-token"))
    if why:
        return JSONResponse({"ok": False, "error": f"Refused: {why}."}, status_code=403)
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not (body.get("action") or body.get("prompt")):
        return JSONResponse({"ok": False, "error": 'Send {"action": "replan"} or {"prompt": "..."}.'}, status_code=400)
    if _run_lock.locked():
        return JSONResponse({"ok": False, "error": "Claude is already running one request. Wait for it."}, status_code=429)
    async with _run_lock:
        if body.get("action"):
            res = await asyncio.to_thread(run.run_preset, str(body["action"]))
        else:
            res = await asyncio.to_thread(run.run_prompt, str(body["prompt"]))
    return JSONResponse(res)
