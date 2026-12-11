"""Chats with Claude Code. Each chat is one Claude session, run by one long-lived process.

The process reads user messages as stream-json lines on stdin and writes events on stdout.
A process gets the same tools and settings as a terminal session, in auto mode with no
permission prompts: an action that needs an approval is refused, because nobody sees a prompt.
Only one process may drive a session, so the runner never starts a second one for a chat.

Claude runs in its own session, detached from the tracker. It reads a named pipe that it holds
open for reading and writing, so its input never ends when a writer closes, and it writes its
events to a file that the runner reads. No pipe ties Claude to the tracker, so Claude keeps
running when the tracker stops, and a new runner attaches to it again.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import signal
import subprocess
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .store import Store

log = logging.getLogger(__name__)

MAX_TEXT = 20_000
MAX_LIVE = 4
SCHEDULE_TOOL = "CronCreate"
STDERR_TAIL = 2_000
LINE_LIMIT = 16 * 1024 * 1024
READ_EVERY_S = 0.05
STREAM_EVENT = b'{"type":"stream_event"'
"""How a partial-answer line starts. It changes only the draft, which a new runner rebuilds."""
SAFE_NAME = re.compile(r"[A-Za-z0-9-]{1,64}")
LAUNCH = 'd=$1; shift; "$@"; echo $? >"$d/exit"'
"""Runs Claude and records its exit code, which a runner that did not start it cannot read."""
DRAFT_EVERY_S = 0.15
STOP_GRACE_S = 10.0
UNDO_WAIT_S = STOP_GRACE_S + 5
EXIT_GRACE_S = 5.0
NOT_LOGGED_IN = "Not logged in"
LOGIN_HINT = (
    "Claude reads its login from ~/.claude/settings.json, not from your shell. For Bedrock, "
    'put "CLAUDE_CODE_USE_BEDROCK": "1" and AWS_PROFILE in its "env" block. See Run in the README.'
)
SYNTHETIC_MODEL = "<synthetic>"
"""Claude Code writes its own notices, such as a login failure, as messages from this model."""

DraftListener = Callable[[str, str], None]
LiveCheck = Callable[[str], Awaitable[bool]]
LIVE_ELSEWHERE = "This session is open in another Claude process. End it there, or branch it."


class ChatError(RuntimeError):
    """A request the runner refuses. The message is safe to show in the UI."""


def claude_args(session_id: str, resume: bool, fork_from: str | None = None) -> list[str]:
    if resume:
        session = ["--resume", session_id]
    elif fork_from:
        session = ["--resume", fork_from, "--fork-session", "--session-id", session_id]
    else:
        session = ["--session-id", session_id]
    return [
        "-p",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--replay-user-messages",
        "--permission-mode",
        "auto",
        "--permission-prompts",
        "none",
        *session,
    ]


def user_line(text: str) -> bytes:
    message = {"type": "user", "message": {"role": "user", "content": text}}
    return (json.dumps(message) + "\n").encode()


TASK_KINDS = {"local_agent": "Agent", "local_bash": "Shell"}


def task_view(task: dict[str, Any]) -> dict[str, str]:
    kind = str(task.get("task_type") or "")
    return {
        "kind": TASK_KINDS.get(kind, kind or "Task"),
        "name": str(task.get("description") or ""),
        "doing": "",
    }


def message_text(event: dict[str, Any]) -> str:
    """The text of a user event, whose content is a string or a list of blocks."""
    content = event.get("message", {}).get("content")
    if isinstance(content, str):
        return content
    blocks = content if isinstance(content, list) else []
    return "\n".join(str(b.get("text", "")) for b in blocks if b.get("type") == "text")


def rewind_line(request_id: str, message_uuid: str) -> bytes:
    """Asks Claude to forget the user message with this uuid and everything after it."""
    request = {
        "type": "control_request",
        "request_id": request_id,
        "request": {"subtype": "rewind_conversation", "target_message_uuid": message_uuid},
    }
    return (json.dumps(request) + "\n").encode()


def interrupt_line(request_id: str) -> bytes:
    request = {
        "type": "control_request",
        "request_id": request_id,
        "request": {"subtype": "interrupt"},
    }
    return (json.dumps(request) + "\n").encode()


TOOL_DETAIL_KEYS = ("description", "file_path", "pattern", "path", "url", "query", "command")


def tool_line(block: dict[str, Any]) -> str:
    name = str(block.get("name", "tool"))
    args = block.get("input") or {}
    detail = next((str(args[k]) for k in TOOL_DETAIL_KEYS if args.get(k)), "")
    detail = detail.strip().splitlines()[0] if detail.strip() else ""
    return f"{name} {detail}".strip()[:300]


def blocked_line(denial: dict[str, Any]) -> str:
    """Names a refused tool call by its command when it has one, so the user sees what ran."""
    args = denial.get("tool_input") or {}
    shown = {"command": args["command"]} if args.get("command") else args
    return "Blocked: " + tool_line({"name": denial.get("tool_name"), "input": shown})


class _Process:
    """A process group that holds one Claude, watched through a pidfd. The runner may or may
    not be its parent, so this works for a process that an earlier runner started."""

    def __init__(self, pid: int, child: subprocess.Popen[bytes] | None = None):
        self.pid = pid
        self._child = child
        self.exited: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        try:
            if pid <= 0:
                raise ProcessLookupError
            self._fd = os.pidfd_open(pid)
        except ProcessLookupError:
            self.exited.set_result(None)
            return
        asyncio.get_running_loop().add_reader(self._fd, self._on_exit)

    @classmethod
    def ended(cls) -> _Process:
        """Stands for a process that is gone. It has no pid to signal."""
        return cls(0)

    @property
    def alive(self) -> bool:
        return not self.exited.done()

    def signal_group(self, signum: int) -> None:
        if self.alive:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.pid, signum)

    def _on_exit(self) -> None:
        asyncio.get_running_loop().remove_reader(self._fd)
        os.close(self._fd)
        if self._child:
            self._child.poll()
        self.exited.set_result(None)


def _ours(pid: int, folder: Path) -> bool:
    """True when pid still leads the process group that runs from folder. A pid that the
    system gave to another program fails this."""
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        return os.getpgid(pid) == pid and str(folder).encode() in cmdline
    except (OSError, ProcessLookupError):
        return False


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def _read_state(folder: Path) -> dict[str, Any]:
    try:
        state = json.loads((folder / "state.json").read_text())
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


@dataclass
class _Live:
    proc: _Process
    started: bool
    folder: Path
    pipe: asyncio.WriteTransport | None
    offset: int = 0
    """Bytes of the event file that the runner has handled, up to the end of a line."""
    tasks: dict[str, dict[str, str]] = field(default_factory=dict)
    """Background tasks and agents that run now, by task id, as Claude last reported them."""
    scheduled: bool = False
    """Claude scheduled a prompt. Claude holds it in memory, so it fires only while it runs."""
    reader: asyncio.Task[None] | None = None
    detached: bool = False
    busy: bool = False
    stopping: bool = False
    closing: bool = False
    end_reason: str = ""
    draft: str = ""
    draft_due: bool = False
    turn_error: str = ""
    held: list[tuple[str, str]] = field(default_factory=list)
    """Messages sent during a turn that Claude does not have yet, as (id, text). The user can
    still cancel them. They go to Claude when it starts its next tool, or when the turn ends."""
    unread: deque[str | None] = field(default_factory=deque)
    """One entry per message from the user that Claude has not read yet. A message sent during
    a turn keeps its text here, and goes into the chat when Claude reads it; any other entry is
    None."""
    sent_id: int | None = None
    """The stored id of the last message that went to Claude at once."""
    last_user: tuple[int, str] | None = None
    """The stored id and Claude's uuid of the user message that this turn answers."""
    turn_output: bool = False
    """The turn put an answer or a tool call in the chat."""
    undo: asyncio.Future[str | None] | None = None
    """Set while a stop takes back the last message. It gives the text to put back in the box."""
    rewind_id: str = ""
    timers: dict[str, asyncio.TimerHandle] = field(default_factory=dict)

    def settle_undo(self, text: str | None) -> None:
        if self.undo and not self.undo.done():
            self.undo.set_result(text)
        self.undo, self.rewind_id = None, ""

    def arm(self, name: str, delay: float, callback: Callable[[], None]) -> None:
        self.disarm(name)
        self.timers[name] = asyncio.get_running_loop().call_later(delay, callback)

    @property
    def has_work(self) -> bool:
        return bool(self.tasks) or self.scheduled

    def save(self) -> None:
        """Keeps what a later runner needs to go on: the read position and the work that runs."""
        state = {"offset": self.offset, "tasks": self.tasks, "scheduled": self.scheduled}
        _write_atomic(self.folder / "state.json", json.dumps(state))

    def disarm(self, name: str) -> None:
        handle = self.timers.pop(name, None)
        if handle:
            handle.cancel()


class ChatRunner:
    def __init__(
        self,
        store: Store,
        command: Sequence[str],
        cwd: Path,
        run_dir: Path,
        timeout: float = 1800.0,
        idle_s: float = 900.0,
        live_elsewhere: LiveCheck | None = None,
    ):
        self._store = store
        self._command = list(command)
        self._cwd = cwd
        self._run_dir = run_dir
        self._timeout = timeout
        self._idle_s = idle_s
        self._live_elsewhere = live_elsewhere
        self._live: dict[str, _Live] = {}
        self._draft_listeners: list[DraftListener] = []
        self._live_listeners: list[Callable[[str], None]] = []
        self._requests = 0
        self._queue_ids = 0
        self._starting = asyncio.Lock()

    @property
    def cwd(self) -> Path:
        return self._cwd

    def owns(self, chat_id: str) -> bool:
        """True while this runner has a process for the chat's session."""
        return chat_id in self._live

    def on_draft(self, listener: DraftListener) -> None:
        """Calls listener(chat_id, text) with the answer so far, at most every DRAFT_EVERY_S."""
        self._draft_listeners.append(listener)

    def tasks(self, chat_id: str) -> list[dict[str, str]]:
        """The chat's background tasks and agents that run now, oldest first."""
        live = self._live.get(chat_id)
        return list(live.tasks.values()) if live else []

    def queued(self, chat_id: str) -> list[dict[str, Any]]:
        """Messages sent during a turn that Claude has not read yet, oldest first. A message
        that Claude does not have yet can still be cancelled."""
        live = self._live.get(chat_id)
        if live is None or not live.busy:
            return []
        sent = [{"id": None, "text": t, "cancellable": False} for t in live.unread if t]
        held = [{"id": i, "text": t, "cancellable": True} for i, t in live.held]
        return sent + held

    def cancel_queued(self, chat_id: str, queue_id: str | None = None) -> list[str]:
        """Takes back held messages: the one with queue_id, or all. Returns their text."""
        live = self._live.get(chat_id)
        if live is None:
            return []
        taken = [t for i, t in live.held if queue_id in (None, i)]
        live.held = [(i, t) for i, t in live.held if queue_id not in (None, i)]
        if taken:
            self._notify_live(chat_id)
        return taken

    def on_live(self, listener: Callable[[str], None]) -> None:
        """Calls listener(chat_id) when a message joins the queue of a busy chat."""
        self._live_listeners.append(listener)

    def running(self, chat_id: str) -> bool:
        live = self._live.get(chat_id)
        return live is not None and live.busy

    def draft(self, chat_id: str) -> str:
        live = self._live.get(chat_id)
        return live.draft if live else ""

    async def send(self, chat_id: str, text: str) -> None:
        chat = self._store.chat(chat_id)
        if chat is None:
            raise ChatError("no such chat")
        text = text.strip()
        if not text:
            raise ChatError("the message is empty")
        if len(text) > MAX_TEXT:
            raise ChatError(f"the message is longer than {MAX_TEXT} characters")
        async with self._starting:
            live = self._live.get(chat_id)
            if live and live.busy and live.stopping:
                raise ChatError("Claude is stopping; send the message when it has stopped")
            if live and live.reader and live.closing:
                await live.reader
                live = None
            if live is None:
                live = await self._start(self._store.chat(chat_id) or chat)
            live.disarm("idle")
            if live.busy:
                self._queue_ids += 1
                live.held.append((f"q{self._queue_ids}", text))
                self._notify_live(chat_id)
                return
            live.unread.append(None)
            self._begin_turn(live)
        live.sent_id = self._store.add_chat_message(chat_id, "user", text)
        self._store.set_chat_state(chat_id, "running")
        self._write(live, user_line(text))

    async def end(self, chat_id: str) -> None:
        """Ends the chat's process, with its turn and background work, and waits for it."""
        live = self._live.get(chat_id)
        if live is None:
            return
        live.held.clear()
        self._retire(live)
        if live.reader:
            try:
                await asyncio.wait_for(asyncio.shield(live.reader), STOP_GRACE_S)
            except TimeoutError:
                self._kill(live)
                await live.reader

    async def stop(self, chat_id: str, undo: bool = False) -> str | None:
        """Stops the turn. With undo, a turn that has no answer and no tool call yet also
        forgets its user message; the result is that message's text, or None."""
        live = self._live.get(chat_id)
        if live is None or not live.busy or live.stopping:
            return None
        live.held.clear()
        live.stopping = True
        self._requests += 1
        live.arm("stop", STOP_GRACE_S, lambda: self._kill(live))
        if undo:
            live.undo = asyncio.get_running_loop().create_future()
        future = live.undo
        self._write(live, interrupt_line(f"stop-{self._requests}"))
        if future is None:
            return None
        try:
            return await asyncio.wait_for(asyncio.shield(future), UNDO_WAIT_S)
        except TimeoutError:
            return None

    async def close(self, keep: bool = True) -> None:
        """Stops following every process. With keep, Claude runs on and a later runner
        attaches to it; without it, each process ends."""
        lives = list(self._live.values())
        if keep:
            for live in lives:
                live.detached = True
            await asyncio.gather(*(live.reader for live in lives if live.reader))
            for live in lives:
                for name in list(live.timers):
                    live.disarm(name)
                if live.pipe:
                    live.pipe.close()
                live.save()
            self._live.clear()
            return
        for live in lives:
            self._retire(live)
        readers = [live.reader for live in lives if live.reader]
        if readers:
            _, slow = await asyncio.wait(readers, timeout=EXIT_GRACE_S)
            for live in lives:
                if live.reader in slow:
                    self._kill(live)
            if slow:
                await asyncio.wait(slow, timeout=EXIT_GRACE_S)

    async def attach(self) -> list[str]:
        """Follows each process that an earlier runner left in the run folder, from where
        that runner stopped. A process that ended since then gives its remaining events, and
        its folder goes. Returns the chat ids it found."""
        if not self._run_dir.is_dir():
            return []
        found = []
        for folder in sorted(self._run_dir.iterdir()):
            chat = self._store.chat(folder.name) if SAFE_NAME.fullmatch(folder.name) else None
            if chat is None or folder.name in self._live:
                log.warning("run folder %s has no chat; leaving it", folder)
                continue
            pid = _read_int(folder / "pid")
            proc = _Process(pid) if pid and _ours(pid, folder) else _Process.ended()
            pipe = await self._open_pipe(folder) if proc.alive else None
            saved = _read_state(folder)
            live = _Live(
                proc=proc,
                started=True,
                folder=folder,
                pipe=pipe,
                offset=int(saved.get("offset", 0)),
                tasks=dict(saved.get("tasks") or {}),
                scheduled=bool(saved.get("scheduled", False)),
            )
            if chat["state"] == "running" and proc.alive:
                self._begin_turn(live)
            elif proc.alive:
                self._arm_idle(live)
            self._live[folder.name] = live
            live.reader = asyncio.ensure_future(self._read(folder.name, live))
            found.append(folder.name)
        return found

    async def _start(self, chat: dict[str, Any]) -> _Live:
        chat_id, resume = chat["id"], chat["session_started"]
        if resume and self._live_elsewhere:
            try:
                elsewhere = await self._live_elsewhere(chat_id)
            except Exception as err:
                message = f"cannot check that no other process runs this session: {err}"
                raise ChatError(message) from None
            if elsewhere:
                raise ChatError(LIVE_ELSEWHERE)
        if len(self._live) >= MAX_LIVE:
            idle = [live for live in self._live.values() if not live.busy and not live.has_work]
            if not idle:
                raise ChatError(
                    f"{MAX_LIVE} chats are answering or have background work; wait for one"
                )
            self._retire(idle[0])
        cwd = Path(chat["cwd"]) if chat.get("cwd") else self._cwd
        if not cwd.is_dir():
            raise ChatError(f"the session folder {cwd} does not exist")
        if shutil.which(self._command[0]) is None:
            raise ChatError(f"cannot start Claude: {self._command[0]} not found")
        folder = self._new_folder(chat_id)
        try:
            proc, pipe = await self._spawn(
                folder, cwd, claude_args(chat_id, resume, chat.get("fork_from"))
            )
        except OSError as err:
            shutil.rmtree(folder, ignore_errors=True)
            raise ChatError(f"cannot start Claude: {err}") from None
        live = _Live(proc=proc, started=resume, folder=folder, pipe=pipe)
        self._live[chat_id] = live
        live.reader = asyncio.ensure_future(self._read(chat_id, live))
        return live

    def _new_folder(self, chat_id: str) -> Path:
        """A private folder for one process: its input pipe, its event file and its errors."""
        if not SAFE_NAME.fullmatch(chat_id):
            raise ChatError("the chat id is not a safe folder name")
        self._run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder = self._run_dir / chat_id
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(mode=0o700)
        os.mkfifo(folder / "in", 0o600)
        for name in ("out.jsonl", "err.log"):
            (folder / name).touch(mode=0o600)
        return folder

    async def _spawn(
        self, folder: Path, cwd: Path, args: list[str]
    ) -> tuple[_Process, asyncio.WriteTransport]:
        claude_in = os.open(folder / "in", os.O_RDWR)
        try:
            with open(folder / "out.jsonl", "ab") as out, open(folder / "err.log", "ab") as err:
                child = subprocess.Popen(
                    ["sh", "-c", LAUNCH, "sh", str(folder), *self._command, *args],
                    cwd=cwd,
                    stdin=claude_in,
                    stdout=out,
                    stderr=err,
                    start_new_session=True,
                )
        finally:
            os.close(claude_in)
        proc = _Process(child.pid, child)
        _write_atomic(folder / "pid", str(child.pid))
        pipe = await self._open_pipe(folder)
        if pipe is None:
            proc.signal_group(signal.SIGKILL)
            raise OSError("cannot open the input pipe")
        return proc, pipe

    @staticmethod
    async def _open_pipe(folder: Path) -> asyncio.WriteTransport | None:
        """Opens Claude's input for writing. None when no process reads it any more."""
        try:
            writer = os.open(folder / "in", os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            return None
        writer_file = open(writer, "wb", buffering=0)  # noqa: SIM115 - the transport closes it
        try:
            pipe, _ = await asyncio.get_running_loop().connect_write_pipe(
                asyncio.Protocol, writer_file
            )
        except OSError:
            writer_file.close()
            return None
        return pipe

    def _retire(self, live: _Live) -> None:
        """Ends an idle process with SIGTERM. Claude saves the session first, so a later
        message resumes it."""
        live.disarm("idle")
        if not live.closing and live.proc.alive:
            live.closing = True
            live.proc.signal_group(signal.SIGTERM)

    def _give_up(self, live: _Live) -> None:
        live.end_reason = f"Claude did not finish in {self._timeout / 60:.0f} minutes."
        self._kill(live)

    def _kill(self, live: _Live) -> None:
        """Kills the process group, so a wrapper such as a shell cannot leave Claude running."""
        live.proc.signal_group(signal.SIGKILL)

    async def _read(self, chat_id: str, live: _Live) -> None:
        """Follows the event file until Claude exits, then reads what is left. It saves its
        place after each line that changes the chat, so a later runner goes on from there."""
        rest, too_long = b"", False
        with open(live.folder / "out.jsonl", "rb") as events:
            events.seek(live.offset)
            while not live.detached:
                done = live.proc.exited.done()
                chunk = events.read(1024 * 1024)
                if not chunk:
                    if done:
                        break
                    await asyncio.sleep(READ_EVERY_S)
                    continue
                *lines, rest = (rest + chunk).split(b"\n")
                changed = False
                for line in lines:
                    live.offset += len(line) + 1
                    if line.strip() and not too_long:
                        self._handle(chat_id, live, line)
                        changed = changed or not line.startswith(STREAM_EVENT)
                if changed:
                    live.save()
                if len(rest) > LINE_LIMIT and not too_long:
                    log.warning(
                        "chat %s: a line from Claude is longer than %d bytes", chat_id, LINE_LIMIT
                    )
                    too_long, rest = True, b""
                    self._kill(live)
        if live.detached:
            return
        code = _read_int(live.folder / "exit")
        if live.pipe:
            live.pipe.close()
        for name in list(live.timers):
            live.disarm(name)
        if self._live.get(chat_id) is live:
            del self._live[chat_id]
        err_text = ""
        with contextlib.suppress(OSError):
            err_text = (
                (live.folder / "err.log").read_bytes()[-STDERR_TAIL:].decode(errors="replace")
            )
        shutil.rmtree(live.folder, ignore_errors=True)
        live.settle_undo(None)
        if live.busy:
            live.busy = False
            self._set_draft(chat_id, live, "")
            if live.end_reason:
                self._fail(chat_id, live.end_reason)
            elif live.stopping or code in (None, 137, 143):
                self._fail(chat_id, "Claude stopped.")
            else:
                detail = err_text.strip().splitlines()[-1] if err_text.strip() else ""
                self._fail(chat_id, f"Claude exit {code}. {detail}".strip())

    def _handle(self, chat_id: str, live: _Live, line: bytes) -> None:
        """Applies one event to the chat. A subagent's steps carry parent_tool_use_id; they are
        not the chat's own turn, so they neither mark it running nor add lines to it."""
        try:
            event = json.loads(line)
        except ValueError:
            return
        kind = event.get("type")
        if kind in ("assistant", "stream_event") and event.get("parent_tool_use_id"):
            return
        if kind == "system" and event.get("subtype") == "init" and not live.started:
            live.started = True
            self._store.set_chat_state(chat_id, "running", session_started=True)
        elif kind == "system" and event.get("subtype") == "background_tasks_changed":
            live.tasks = {
                str(t.get("task_id")): {
                    **task_view(t),
                    "doing": live.tasks.get(str(t.get("task_id")), {}).get("doing", ""),
                }
                for t in event.get("tasks") or []
            }
            self._notify_live(chat_id)
        elif kind == "system" and event.get("subtype") == "task_progress":
            task = live.tasks.get(str(event.get("task_id")))
            doing = str(event.get("description") or "")
            if task is not None and doing != task["name"] and doing != task["doing"]:
                task["doing"] = doing
                self._notify_live(chat_id)
        elif kind == "stream_event":
            self._claude_works(chat_id, live)
            delta = event.get("event", {}).get("delta", {})
            if delta.get("type") == "text_delta":
                self._set_draft(chat_id, live, live.draft + str(delta.get("text", "")))
        elif kind == "assistant":
            self._claude_works(chat_id, live)
            message = event.get("message", {})
            synthetic = message.get("model") == SYNTHETIC_MODEL
            for block in message.get("content", []):
                if block.get("type") == "text" and block.get("text", "").strip():
                    if synthetic:
                        live.turn_error = block["text"]
                        log.warning("chat %s: Claude Code says: %s", chat_id, block["text"][:500])
                    role = "error" if synthetic else "assistant"
                    live.turn_output = True
                    self._store.add_chat_message(chat_id, role, block["text"])
                    if synthetic and block["text"].startswith(NOT_LOGGED_IN):
                        self._store.add_chat_message(chat_id, "error", LOGIN_HINT)
                    self._set_draft(chat_id, live, "")
                elif block.get("type") == "tool_use":
                    live.scheduled = live.scheduled or block.get("name") == SCHEDULE_TOOL
                    live.turn_output = True
                    self._store.add_chat_message(chat_id, "tool", tool_line(block))
                    self._deliver_held(chat_id, live)
        elif kind == "user" and event.get("isReplay"):
            self._claude_works(chat_id, live)
            uuid = str(event.get("uuid") or "")
            live.last_user = None
            if event.get("origin") or event.get("isSynthetic"):
                if text := message_text(event):
                    self._store.add_chat_message(chat_id, "user", text)
            elif live.unread:
                text = live.unread.popleft()
                stored = (
                    live.sent_id
                    if text is None
                    else self._store.add_chat_message(chat_id, "user", text)
                )
                if stored is not None and uuid:
                    live.last_user = (stored, uuid)
        elif kind == "control_response":
            self._rewound(chat_id, live, event.get("response") or {})
        elif kind == "result":
            self._finish_turn(chat_id, live, event)

    def _claude_works(self, chat_id: str, live: _Live) -> None:
        """Marks a turn that Claude starts by itself, such as after a background task ends."""
        if not live.busy:
            self._begin_turn(live)
            self._store.set_chat_state(chat_id, "running")

    def _begin_turn(self, live: _Live) -> None:
        live.busy, live.stopping, live.draft, live.turn_error = True, False, "", ""
        live.turn_output, live.last_user = False, None
        live.arm("turn", self._timeout, lambda: self._give_up(live))

    def _finish_turn(self, chat_id: str, live: _Live, result: dict[str, Any]) -> None:
        live.disarm("turn")
        live.disarm("stop")
        stopped = live.stopping
        self._set_draft(chat_id, live, "")
        rewinding = stopped and not live.unread and self._rewind(live)
        if not rewinding:
            live.settle_undo(None)
        if result.get("is_error") and not rewinding:
            text = "Stopped." if stopped else str(result.get("result") or result.get("subtype"))
            if text != live.turn_error:
                log.warning("chat %s: turn failed: %s", chat_id, text[:500])
                self._store.add_chat_message(chat_id, "error", text[:2000])
        for denial in result.get("permission_denials") or []:
            self._store.add_chat_message(chat_id, "error", blocked_line(denial))
        if stopped:
            for text in live.unread:
                if text is not None:
                    self._store.add_chat_message(chat_id, "user", text)
            live.unread.clear()
        else:
            self._deliver_held(chat_id, live)
        if live.unread:
            self._begin_turn(live)
            return
        live.busy, live.stopping = False, False
        self._store.set_chat_state(chat_id, "idle")
        self._arm_idle(live)

    def _rewind(self, live: _Live) -> bool:
        """Asks Claude to forget the stopped turn's message, when the stop asked for it and
        the turn shows nothing yet. True when the request went out."""
        if live.undo is None:
            return False
        if live.turn_output or live.last_user is None:
            live.settle_undo(None)
            return False
        self._requests += 1
        live.rewind_id = f"rewind-{self._requests}"
        self._write(live, rewind_line(live.rewind_id, live.last_user[1]))
        return True

    def _rewound(self, chat_id: str, live: _Live, response: dict[str, Any]) -> None:
        if not live.rewind_id or response.get("request_id") != live.rewind_id:
            return
        answer = response.get("response") or {}
        target, live.last_user = live.last_user, None
        if answer.get("rewound") and target:
            log.info("chat %s: took back the last message", chat_id)
            self._store.delete_chat_message(chat_id, target[0])
            live.settle_undo(str(answer.get("prefillText") or ""))
            return
        log.warning("chat %s: Claude did not take back the message: %s", chat_id, answer)
        self._store.add_chat_message(chat_id, "error", "Stopped.")
        live.settle_undo(None)

    def _arm_idle(self, live: _Live) -> None:
        """Ends the process after idle_s with no message, unless background work still runs."""

        def expired() -> None:
            if live.has_work:
                self._arm_idle(live)
            else:
                self._retire(live)

        live.arm("idle", self._idle_s, expired)

    def _write(self, live: _Live, line: bytes) -> None:
        """Queues bytes on Claude's input. The pipe buffer holds them; a dead pipe kills Claude."""
        if live.pipe is None or live.pipe.is_closing():
            self._kill(live)
            return
        live.pipe.write(line)

    def _deliver_held(self, chat_id: str, live: _Live) -> None:
        if not live.held:
            return
        for _, text in live.held:
            live.unread.append(text)
            self._write(live, user_line(text))
        live.held.clear()
        self._notify_live(chat_id)

    def _notify_live(self, chat_id: str) -> None:
        for listener in self._live_listeners:
            listener(chat_id)

    def _set_draft(self, chat_id: str, live: _Live, text: str) -> None:
        live.draft = text
        if live.draft_due:
            return
        live.draft_due = True

        def flush() -> None:
            live.draft_due = False
            for listener in self._draft_listeners:
                listener(chat_id, live.draft)

        asyncio.get_running_loop().call_later(DRAFT_EVERY_S, flush)

    def _fail(self, chat_id: str, message: str) -> None:
        log.warning("chat %s: %s", chat_id, message)
        self._store.add_chat_message(chat_id, "error", message)
        self._store.set_chat_state(chat_id, "idle")
