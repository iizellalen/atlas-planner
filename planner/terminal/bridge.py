"""Pseudo-terminal sessions running the real `claude` CLI in the Atlas folder.

- A session = one `claude` process in its own pty (cwd = the repo root).
- A WebSocket attaches to one session. When the socket closes, the session waits
  10 minutes for a reconnect (same tab reload, wifi blip): output is kept (last ~200k
  characters) and replayed. After 10 minutes alone it is killed.
- Restart (or `kill`) ends the process at once. At most MAX_SESSIONS run at a time.
- Claude Code's normal permission prompts stay on (no --dangerously-skip-permissions).

The reading side is one small thread per session (blocking os.read); output goes to the
attached socket's loop with call_soon_threadsafe, so a session can outlive the socket (and its loop).
"""

from __future__ import annotations

import asyncio
import codecs
import fcntl
import os
import pty
import secrets
import signal
import struct
import termios
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from planner import config
from planner.terminal.claude import child_env, find_claude

GRACE_S = 600  # keep a detached session this long
MAX_SESSIONS = 3
BUFFER_CHARS = 200_000


def claude_argv(mode: str = "new") -> list[str] | None:
    """The command to run (tests replace this). None = claude is not installed."""
    path = find_claude()
    if not path:
        return None
    argv = [path, "--continue"] if mode == "continue" else [path]
    mem = _memory_prompt()
    return argv + (["--append-system-prompt", mem] if mem else [])


def _memory_prompt() -> str:
    """Atlas's memory about the user, so the Terminal page's claude knows what the thinking runs know."""
    try:
        from planner.db import session_scope
        from planner.services import memory

        with session_scope(config.database_url()) as s:
            mem = memory.as_prompt(s, 4000)
    except Exception:  # noqa: BLE001 — never block the terminal on this
        return ""
    return ("What Atlas knows about the user (`atlas memory show`; add with `atlas memory add`):\n" + mem) if mem else ""


def _clamp(v, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


@dataclass
class Session:
    """Not tied to one event loop: each attached socket brings its own (loop, queue)."""
    id: str
    pid: int
    fd: int
    started: float = field(default_factory=time.time)
    chunks: deque = field(default_factory=deque)
    size: int = 0
    listener: tuple | None = None  # (loop, asyncio.Queue) of the attached socket
    expiry: threading.Timer | None = None
    exit_code: int | None = None
    closed: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _write_lock: threading.Lock = field(default_factory=threading.Lock)

    # ------------------------------------------------------------ output (reader thread)
    def _deliver(self, text: str | None) -> None:
        with self._lock:
            if text is None:
                self.closed = True
                SESSIONS.pop(self.id, None)
                if self.expiry:
                    self.expiry.cancel()
            else:
                self.chunks.append(text)
                self.size += len(text)
                while self.size > BUFFER_CHARS and len(self.chunks) > 1:
                    self.size -= len(self.chunks.popleft())
            listener = self.listener
        if listener:
            _notify(listener, text)

    def _reader(self) -> None:
        dec = codecs.getincrementaldecoder("utf-8")("replace")
        while True:
            try:
                data = os.read(self.fd, 65536)
            except OSError:  # EIO: the process ended (macOS), or the fd was closed
                data = b""
            if not data:
                break
            text = dec.decode(data)
            if text:
                self._deliver(text)
        try:
            os.close(self.fd)
        except OSError:
            pass
        self.exit_code = _reap(self.pid)
        self._deliver(None)

    # ------------------------------------------------------------ input
    def write(self, data: str) -> None:  # blocking; called through asyncio.to_thread
        raw = data.encode("utf-8", "replace")
        with self._write_lock:
            while raw and not self.closed:
                try:
                    n = os.write(self.fd, raw)
                except BlockingIOError:
                    time.sleep(0.01)
                    continue
                except OSError:
                    return
                raw = raw[n:]

    def resize(self, cols, rows) -> None:
        if self.closed:
            return
        cols, rows = _clamp(cols, 10, 500, 80), _clamp(rows, 4, 200, 24)
        try:
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass

    # ------------------------------------------------------------ attach / detach / kill
    def attach(self) -> tuple[asyncio.Queue, str]:
        """This socket takes the session over (an older one is told and closes).
        Returns (queue of new output, everything printed so far), atomically."""
        q: asyncio.Queue = asyncio.Queue()
        with self._lock:
            old, self.listener = self.listener, (asyncio.get_running_loop(), q)
            if self.expiry:
                self.expiry.cancel()
                self.expiry = None
            replay = "".join(self.chunks)
        if old:
            _notify(old, _TAKEN)
        return q, replay

    def detach(self, q: asyncio.Queue) -> None:
        with self._lock:
            if not self.listener or self.listener[1] is not q:
                return  # another socket already took over
            self.listener = None
            if not self.closed:
                self.expiry = threading.Timer(GRACE_S, self.kill)
                self.expiry.daemon = True
                self.expiry.start()

    def kill(self) -> None:
        if self.closed:
            return
        for sig in (signal.SIGHUP, signal.SIGTERM):
            try:
                os.killpg(self.pid, sig)
            except OSError:
                pass

        def hard_kill():
            if not self.closed:
                try:
                    os.killpg(self.pid, signal.SIGKILL)
                except OSError:
                    pass
        timer = threading.Timer(3.0, hard_kill)
        timer.daemon = True
        timer.start()


def _notify(listener: tuple, item) -> None:
    loop, q = listener
    try:
        loop.call_soon_threadsafe(q.put_nowait, item)
    except RuntimeError:
        pass  # that socket's loop is gone


_TAKEN = "\x00taken"  # sentinel: the session was opened in another tab
SESSIONS: dict[str, Session] = {}


def _reap(pid: int) -> int | None:
    try:
        _, status = os.waitpid(pid, 0)
    except ChildProcessError:
        return None
    return os.waitstatus_to_exitcode(status)


def spawn(argv: list[str], cols=80, rows=24) -> Session:
    """Start argv in a new pty, cwd = the Atlas repo root."""
    alive = [x for x in SESSIONS.values() if not x.closed]
    if len(alive) >= MAX_SESSIONS:  # the oldest detached one makes room; else refuse
        idle = sorted((x for x in alive if x.listener is None), key=lambda x: x.started)
        if not idle:
            raise RuntimeError(f"Already {MAX_SESSIONS} terminals open. Close one first.")
        idle[0].kill()
    env, cwd = child_env(), str(config.ROOT)
    winsize = struct.pack("HHHH", _clamp(rows, 4, 200, 24), _clamp(cols, 10, 500, 80), 0, 0)
    pid, fd = pty.fork()  # child: new session, the pty is its controlling terminal
    if pid == 0:  # child: only exec from here on
        try:
            fcntl.ioctl(0, termios.TIOCSWINSZ, winsize)
            os.chdir(cwd)
            os.execve(argv[0], argv, env)
        finally:
            os._exit(127)
    sess = Session(id=secrets.token_hex(12), pid=pid, fd=fd)
    SESSIONS[sess.id] = sess
    threading.Thread(target=sess._reader, name=f"pty-{sess.id[:6]}", daemon=True).start()
    return sess


def get(session_id: str | None) -> Session | None:
    s = SESSIONS.get(session_id or "")
    return s if s and not s.closed else None


def kill_all() -> None:
    for s in list(SESSIONS.values()):
        s.kill()
