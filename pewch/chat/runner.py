"""Chats with a coding agent. Each chat is one agent session, run by one long-lived process.
The harness gives the agent's command line and the lines it reads, and turns the lines it
writes into events. Only one process may drive a session, so the runner never starts a second
one for a chat.

The agent runs in its own session, detached from pewch. It reads a named pipe that it
holds open for reading and writing, so its input never ends when a writer closes, and it writes
its events to a file that the runner reads. No pipe ties the agent to pewch, so it keeps
running when pewch stops, and a new runner attaches to it again.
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
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import astuple, dataclass, field
from pathlib import Path
from typing import Any

from ..agents.harness import (
    Answer,
    Busy,
    Delta,
    Echo,
    Event,
    Harness,
    Notice,
    Progress,
    Rewound,
    Scheduled,
    Started,
    Tasks,
    Titled,
    Tool,
    TurnEnded,
    Unscheduled,
)
from ..store import Store, first_line
from ..system.process import ExitWatch, arguments
from .message_parts import agent_prompt

log = logging.getLogger(__name__)

MAX_TEXT = 20_000
MAX_LIVE = 16
"""A guard against a fault that starts processes without end. An agent with its MCP servers
uses up to about 300 MB."""
STDERR_TAIL = 2_000
LINE_LIMIT = 16 * 1024 * 1024
READ_EVERY_S = 0.05
SAFE_NAME = re.compile(r"[A-Za-z0-9-]{1,64}")
LAUNCH = 'd=$1; shift; "$@"; echo $? >"$d/exit"'
"""Runs Claude and records its exit code, which a runner that did not start it cannot read."""
DRAFT_EVERY_S = 0.15
STOP_GRACE_S = 10.0
JOB_GRACE_S = 60.0
"""How long after its last run time a scheduled job still counts, so its turn can start."""
MAX_TITLE_PROMPT = 2000
UNDO_WAIT_S = STOP_GRACE_S + 5
EXIT_GRACE_S = 5.0
DraftListener = Callable[[str, str], None]
LiveCheck = Callable[[str], Awaitable[bool]]
LIVE_ELSEWHERE = "This session is open in another Claude process. End it there, or branch it."


class ChatError(RuntimeError):
    """A request the runner refuses. The message is safe to show in the UI."""


def _signal_group(pid: int, signum: int) -> None:
    """macOS answers EPERM for a group in which every process has exited."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signum)


class _Process:
    """A process group that holds one Claude, watched until it exits. The runner may or may
    not be its parent, so this works for a process that an earlier runner started."""

    def __init__(self, pid: int, child: subprocess.Popen[bytes] | None = None):
        self.pid = pid
        self._child = child
        self.exited: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        try:
            if pid <= 0:
                raise ProcessLookupError
            self._watch = ExitWatch(pid)
        except ProcessLookupError:
            if child:
                child.wait()
            self.exited.set_result(None)
            return
        asyncio.get_running_loop().add_reader(self._watch, self._on_exit)

    @classmethod
    def ended(cls) -> _Process:
        """Stands for a process that is gone. It has no pid to signal."""
        return cls(0)

    @property
    def alive(self) -> bool:
        return not self.exited.done()

    def signal_group(self, signum: int) -> None:
        if self.alive:
            _signal_group(self.pid, signum)

    def _on_exit(self) -> None:
        asyncio.get_running_loop().remove_reader(self._watch)
        self._watch.close()
        if self._child:
            self._child.wait()
        self.exited.set_result(None)


def _ours(pid: int, folder: Path) -> bool:
    """True when pid still leads the process group that runs from folder. A pid that the
    system gave to another program fails this. Paths compare by their real path, so a folder
    that moved behind a link at its old path keeps its process."""
    try:
        real = folder.resolve()
        named = (Path(os.fsdecode(arg)).resolve() for arg in arguments(pid) if arg.startswith(b"/"))
        return os.getpgid(pid) == pid and real in named
    except OSError, ProcessLookupError:
        return False


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def _saved_jobs(harness: Harness, folder: Path, saved: dict[str, Any]) -> dict[str, float | None]:
    """The scheduled jobs in a saved state. A state with only a "scheduled" mark does not name
    its jobs, so they come from the events that the runner has handled."""
    if "jobs" in saved or not saved.get("scheduled"):
        return dict(saved.get("jobs") or {})
    jobs: dict[str, float | None] = {}
    left = int(saved.get("offset", 0))
    with open(folder / "out.jsonl", "rb") as events:
        for line in events:
            left -= len(line)
            if left < 0:
                break
            if harness.draft_only(line):
                continue
            for event in harness.parse(line):
                if isinstance(event, Scheduled):
                    jobs[event.job_id] = event.until
                elif isinstance(event, Unscheduled):
                    jobs.pop(event.job_id, None)
    return jobs


def _read_state(folder: Path) -> dict[str, Any]:
    try:
        state = json.loads((folder / "state.json").read_text())
    except OSError, ValueError:
        return {}
    return state if isinstance(state, dict) else {}


def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except OSError, ValueError:
        return None


@dataclass(frozen=True)
class _Held:
    id: str
    text: str
    send_id: str | None = None


@dataclass
class _Live:
    harness: Harness
    proc: _Process
    started: bool
    folder: Path
    pipe: asyncio.WriteTransport | None
    offset: int = 0
    """Bytes of the event file that the runner has handled, up to the end of a line."""
    tasks: dict[str, dict[str, str]] = field(default_factory=dict)
    """Background tasks and agents that run now, by task id, as Claude last reported them."""
    jobs: dict[str, float | None] = field(default_factory=dict)
    """Prompts that the agent scheduled, by job id, with the time each one ends. The agent
    holds them in memory, so they fire only while it runs."""
    named: bool = False
    """The runner asked the agent to name the session, once per process."""
    reader: asyncio.Task[None] | None = None
    detached: bool = False
    busy: bool = False
    stopping: bool = False
    closing: bool = False
    draft: str = ""
    draft_due: bool = False
    turn_error: str = ""
    held: list[_Held] = field(default_factory=list)
    """Messages sent during a turn that Claude does not have yet. The user can still cancel
    them. They go to Claude when it starts its next tool, or when the turn ends."""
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
        now = time.time()
        return bool(self.tasks) or any(
            until is None or now < until + JOB_GRACE_S for until in self.jobs.values()
        )

    def save(self) -> None:
        """Keeps what a later runner needs to go on: the read position, the work that runs and
        the messages that Claude has not read."""
        state = {
            "offset": self.offset,
            "tasks": self.tasks,
            "jobs": self.jobs,
            "held": [astuple(h) for h in self.held],
            "unread": list(self.unread),
            "sent_id": self.sent_id,
        }
        _write_atomic(self.folder / "state.json", json.dumps(state))

    def disarm(self, name: str) -> None:
        handle = self.timers.pop(name, None)
        if handle:
            handle.cancel()


class ChatRunner:
    def __init__(
        self,
        store: Store,
        harnesses: Mapping[str, Harness],
        cwd: Path,
        run_dir: Path,
        idle_s: float = 900.0,
        live_elsewhere: LiveCheck | None = None,
    ):
        self._store = store
        self._harnesses = dict(harnesses)
        self._cwd = cwd
        self._run_dir = run_dir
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

    def agents(self) -> list[dict[str, str]]:
        """The agents that a new chat can use: each harness whose program is on this host."""
        return [
            {"name": name, "label": harness.label}
            for name, harness in self._harnesses.items()
            if shutil.which(harness.command[0])
        ]

    def label(self, name: str) -> str:
        harness = self._harnesses.get(name)
        return harness.label if harness else name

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
        held = [{"id": h.id, "text": h.text, "cancellable": True} for h in live.held]
        return sent + held

    def cancel_queued(self, chat_id: str, queue_id: str | None = None) -> list[str]:
        """Takes back held messages: the one with queue_id, or all. Returns their text."""
        live = self._live.get(chat_id)
        if live is None:
            return []
        taken = [h for h in live.held if queue_id in (None, h.id)]
        if taken:
            live.held = [h for h in live.held if h not in taken]
            self._settle_sends(chat_id, taken)
            live.save()
            self._notify_live(chat_id)
        return [h.text for h in taken]

    def _settle_sends(self, chat_id: str, held: list[_Held]) -> None:
        """A late repeat of these messages does nothing, although they left the queue."""
        for message in held:
            if message.send_id:
                self._store.add_send(chat_id, message.send_id)

    def on_live(self, listener: Callable[[str], None]) -> None:
        """Calls listener(chat_id) when a message joins the queue of a busy chat."""
        self._live_listeners.append(listener)

    def running(self, chat_id: str) -> bool:
        live = self._live.get(chat_id)
        return live is not None and live.busy

    def draft(self, chat_id: str) -> str:
        live = self._live.get(chat_id)
        return live.draft if live else ""

    async def send(self, chat_id: str, text: str, send_id: str | None = None) -> None:
        """Gives the message to the agent, or holds it while a turn runs. A repeat of an
        accepted send_id does nothing, so a page that got no answer can send again."""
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
            if send_id and (
                self._store.has_send(chat_id, send_id)
                or (live and any(h.send_id == send_id for h in live.held))
            ):
                return
            if live and live.busy and live.stopping:
                raise ChatError(f"{live.harness.label} is stopping; send it when it has stopped")
            if live and live.reader and live.closing:
                await live.reader
                live = None
            if live is None:
                live = await self._start(self._store.chat(chat_id) or chat)
            if live.busy:
                self._queue_ids += 1
                live.held.append(_Held(f"q{self._queue_ids}", text, send_id))
                live.save()
                self._store.mark_asked(chat_id)
                self._notify_live(chat_id)
                return
            live.unread.append(None)
            self._begin_turn(live)
        if send_id:
            self._store.add_send(chat_id, send_id)
        live.sent_id = self._store.add_chat_message(chat_id, "user", text)
        self._store.set_chat_state(chat_id, "running")
        self._write(live, live.harness.user(text))
        live.save()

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
        self._settle_sends(chat_id, live.held)
        live.held.clear()
        live.save()
        live.stopping = True
        self._requests += 1
        live.arm("stop", STOP_GRACE_S, lambda: self._kill(live))
        if undo:
            live.undo = asyncio.get_running_loop().create_future()
        future = live.undo
        self._write(live, live.harness.interrupt(f"stop-{self._requests}"))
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
            harness = self._harnesses.get(chat["harness"])
            if harness is None:
                log.warning(
                    "run folder %s is for %s, which this server lacks", folder, chat["harness"]
                )
                continue
            pid = _read_int(folder / "pid")
            proc = _Process(pid) if pid and _ours(pid, folder) else _Process.ended()
            pipe = await self._open_pipe(folder) if proc.alive else None
            saved = _read_state(folder)
            live = _Live(
                harness=harness,
                proc=proc,
                started=True,
                folder=folder,
                pipe=pipe,
                offset=int(saved.get("offset", 0)),
                tasks=dict(saved.get("tasks") or {}),
                jobs=_saved_jobs(harness, folder, saved),
                held=[_Held(*h) for h in saved.get("held", [])],
                unread=deque(saved.get("unread", [])),
                sent_id=saved.get("sent_id"),
            )
            self._queue_ids = max([self._queue_ids, *(int(h.id[1:]) for h in live.held)])
            if chat["state"] == "running" and proc.alive:
                self._begin_turn(live)
            elif proc.alive:
                self._arm_idle(live)
            self._live[folder.name] = live
            live.reader = asyncio.ensure_future(self._read(folder.name, live))
            found.append(folder.name)
        return found

    def _harness(self, chat: dict[str, Any]) -> Harness:
        harness = self._harnesses.get(chat["harness"])
        if harness is None:
            raise ChatError(f"this server cannot run {chat['harness']} chats")
        return harness

    async def _start(self, chat: dict[str, Any]) -> _Live:
        chat_id, resume = chat["id"], chat["session_started"]
        harness = self._harness(chat)
        if resume and self._live_elsewhere:
            try:
                elsewhere = await self._live_elsewhere(chat["session_id"])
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
        if shutil.which(harness.command[0]) is None:
            raise ChatError(f"cannot start {harness.label}: {harness.command[0]} not found")
        folder = self._new_folder(chat_id)
        try:
            command = harness.launch(chat["session_id"], resume, chat.get("fork_from"))
            proc, pipe = await self._spawn(folder, cwd, command)
        except OSError as err:
            shutil.rmtree(folder, ignore_errors=True)
            raise ChatError(f"cannot start {harness.label}: {err}") from None
        live = _Live(harness=harness, proc=proc, started=resume, folder=folder, pipe=pipe)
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
        self, folder: Path, cwd: Path, command: list[str]
    ) -> tuple[_Process, asyncio.WriteTransport]:
        claude_in = os.open(folder / "in", os.O_RDWR)
        try:
            with open(folder / "out.jsonl", "ab") as out, open(folder / "err.log", "ab") as err:
                child = subprocess.Popen(
                    ["sh", "-c", LAUNCH, "sh", str(folder), *command],
                    cwd=cwd,
                    stdin=claude_in,
                    stdout=out,
                    stderr=err,
                    start_new_session=True,
                )
        finally:
            os.close(claude_in)
        # Until the runner holds the process, a failure here kills it. A process that the
        # runner does not hold keeps its session open, so no later message can resume it.
        try:
            proc = _Process(child.pid, child)
            _write_atomic(folder / "pid", str(child.pid))
            pipe = await self._open_pipe(folder)
            if pipe is None:
                raise OSError("cannot open the input pipe")
        except BaseException:
            _signal_group(child.pid, signal.SIGKILL)
            child.wait()
            raise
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
                        changed = changed or not live.harness.draft_only(line)
                if changed:
                    live.save()
                if len(rest) > LINE_LIMIT and not too_long:
                    log.warning(
                        "chat %s: a line from the agent is longer than %d bytes",
                        chat_id,
                        LINE_LIMIT,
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
        lost = [t for t in live.unread if t is not None] + [h.text for h in live.held]
        for text in lost:
            self._store.add_chat_message(chat_id, "user", text, asked=False)
        self._settle_sends(chat_id, live.held)
        if lost and not live.busy:
            self._fail(chat_id, f"{live.harness.label} stopped before it read the last message.")
        if live.busy:
            live.busy = False
            self._set_draft(chat_id, live, "")
            if live.stopping or code in (None, 137, 143):
                self._fail(chat_id, f"{live.harness.label} stopped.")
            else:
                detail = err_text.strip().splitlines()[-1] if err_text.strip() else ""
                self._fail(chat_id, f"{live.harness.label} exit {code}. {detail}".strip())

    def _handle(self, chat_id: str, live: _Live, line: bytes) -> None:
        for event in live.harness.parse(line):
            self._apply(chat_id, live, event)

    def _apply(self, chat_id: str, live: _Live, event: Event) -> None:
        match event:
            case Started(session_id) if not live.started:
                live.started = True
                if session_id:
                    self._store.set_chat_session(chat_id, session_id)
                self._store.set_chat_state(chat_id, "running", session_started=True)
            case Busy():
                self._claude_works(chat_id, live)
            case Tasks(tasks):
                live.tasks = {
                    task_id: {**view, "doing": live.tasks.get(task_id, {}).get("doing", "")}
                    for task_id, view in tasks.items()
                }
                self._notify_live(chat_id)
            case Progress(task_id, doing):
                task = live.tasks.get(task_id)
                if task is not None and doing != task["name"] and doing != task["doing"]:
                    task["doing"] = doing
                    self._notify_live(chat_id)
            case Delta(text):
                self._set_draft(chat_id, live, live.draft + text)
            case Answer(text):
                live.turn_output = True
                self._store.add_chat_message(chat_id, "assistant", text)
                self._set_draft(chat_id, live, "")
            case Notice(text, hint):
                live.turn_error = text
                log.warning("chat %s: the agent says: %s", chat_id, text[:500])
                live.turn_output = True
                self._store.add_chat_message(chat_id, "error", text)
                if hint:
                    self._store.add_chat_message(chat_id, "error", hint)
                self._set_draft(chat_id, live, "")
            case Scheduled(job_id, until):
                live.jobs[job_id] = until
            case Unscheduled(job_id):
                live.jobs.pop(job_id, None)
            case Tool(line):
                live.turn_output = True
                self._store.add_chat_message(chat_id, "tool", line)
                self._deliver_held(chat_id, live)
            case Echo(ref, text, external, source):
                live.last_user = None
                if external:
                    if text:
                        self._store.add_chat_message(
                            chat_id, "user", agent_prompt(text, source), asked=False
                        )
                elif live.unread:
                    unread = live.unread.popleft()
                    stored = (
                        live.sent_id
                        if unread is None
                        else self._store.add_chat_message(chat_id, "user", unread, asked=False)
                    )
                    if stored is not None and ref:
                        live.last_user = (stored, ref)
            case Rewound():
                self._rewound(chat_id, live, event)
            case Titled(title):
                self._store.set_chat_title(chat_id, first_line(title))
            case TurnEnded():
                self._finish_turn(chat_id, live, event)

    def _claude_works(self, chat_id: str, live: _Live) -> None:
        """Marks a turn that Claude starts by itself, such as after a background task ends."""
        if not live.busy:
            self._begin_turn(live)
            self._store.set_chat_state(chat_id, "running")

    def _begin_turn(self, live: _Live) -> None:
        live.busy, live.stopping, live.draft, live.turn_error = True, False, "", ""
        live.turn_output, live.last_user = False, None
        live.disarm("idle")

    def _finish_turn(self, chat_id: str, live: _Live, result: TurnEnded) -> None:
        live.disarm("stop")
        stopped = live.stopping
        self._set_draft(chat_id, live, "")
        rewinding = stopped and not live.unread and self._rewind(live)
        if not rewinding:
            live.settle_undo(None)
        if result.error and not rewinding:
            text = "Stopped." if stopped else result.error
            if text != live.turn_error:
                log.warning("chat %s: turn failed: %s", chat_id, text[:500])
                self._store.add_chat_message(chat_id, "error", text[:2000])
        for line in result.blocked:
            self._store.add_chat_message(chat_id, "error", line)
        if stopped:
            for text in live.unread:
                if text is not None:
                    self._store.add_chat_message(chat_id, "user", text, asked=False)
            live.unread.clear()
        else:
            self._deliver_held(chat_id, live)
        if live.unread:
            self._begin_turn(live)
            return
        live.busy, live.stopping = False, False
        self._store.set_chat_state(chat_id, "idle")
        if not result.error:
            self._ask_name(chat_id, live)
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
        request = live.harness.rewind(f"rewind-{self._requests}", live.last_user[1])
        if request is None:
            live.settle_undo(None)
            return False
        live.rewind_id = f"rewind-{self._requests}"
        self._write(live, request)
        return True

    def _ask_name(self, chat_id: str, live: _Live) -> None:
        """A chat that still has the first line of its first message as its title asks the
        agent for a name. A title that came from anywhere else stays."""
        if live.named:
            return
        live.named = True
        chat, first = self._store.chat(chat_id), self._store.first_user_text(chat_id)
        if chat is None or not first or chat["title"] != first_line(first):
            return
        self._requests += 1
        line = live.harness.title(f"title-{self._requests}", first[:MAX_TITLE_PROMPT])
        if line:
            self._write(live, line)

    def _rewound(self, chat_id: str, live: _Live, answer: Rewound) -> None:
        if not live.rewind_id or answer.request_id != live.rewind_id:
            return
        target, live.last_user = live.last_user, None
        if answer.ok and target:
            log.info("chat %s: took back the last message", chat_id)
            self._store.delete_chat_message(chat_id, target[0])
            live.settle_undo(answer.prefill)
            return
        log.warning("chat %s: the agent did not take back the message: %s", chat_id, answer.detail)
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
        for message in live.held:
            live.unread.append(message.text)
            self._write(live, live.harness.user(message.text))
        self._settle_sends(chat_id, live.held)
        live.held.clear()
        live.save()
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
