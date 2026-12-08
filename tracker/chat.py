"""Chats with Claude Code. Each chat is one Claude session, and each message is one headless run.

A run can only read files: it gets the Read, Grep and Glob tools, no MCP servers, and
`dontAsk`, so any other action is refused instead of waiting for an approval nobody sees.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .store import Store

log = logging.getLogger(__name__)

READ_TOOLS = "Read,Grep,Glob"
DENIED_PATHS = ("~/.aws/**", "~/.ssh/**", "~/.claude/**", "**/.env")
MAX_TEXT = 20_000
MAX_RUNNING = 3
STDERR_TAIL = 2_000


class ChatError(RuntimeError):
    """A request the runner refuses. The message is safe to show in the UI."""


def claude_args(session_id: str, resume: bool) -> list[str]:
    session = ["--resume", session_id] if resume else ["--session-id", session_id]
    denied = [f"Read({p})" for p in DENIED_PATHS]
    return [
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--tools",
        READ_TOOLS,
        "--strict-mcp-config",
        "--permission-mode",
        "dontAsk",
        "--disallowedTools",
        ",".join(denied),
        *session,
    ]


def tool_line(block: dict[str, Any]) -> str:
    name = str(block.get("name", "tool"))
    args = block.get("input") or {}
    detail = args.get("file_path") or args.get("pattern") or args.get("path") or ""
    return f"{name} {detail}".strip()[:300]


class ChatRunner:
    def __init__(self, store: Store, command: Sequence[str], cwd: Path, timeout: float = 1800.0):
        self._store = store
        self._command = list(command)
        self._cwd = cwd
        self._timeout = timeout
        self._runs: dict[str, asyncio.Task[None]] = {}
        self._procs: dict[str, asyncio.subprocess.Process] = {}

    @property
    def cwd(self) -> Path:
        return self._cwd

    def running(self, chat_id: str) -> bool:
        run = self._runs.get(chat_id)
        return run is not None and not run.done()

    async def send(self, chat_id: str, text: str) -> None:
        chat = self._store.chat(chat_id)
        if chat is None:
            raise ChatError("no such chat")
        text = text.strip()
        if not text:
            raise ChatError("the message is empty")
        if len(text) > MAX_TEXT:
            raise ChatError(f"the message is longer than {MAX_TEXT} characters")
        if self.running(chat_id):
            raise ChatError("Claude is still answering in this chat")
        if sum(1 for run in self._runs.values() if not run.done()) >= MAX_RUNNING:
            raise ChatError(f"{MAX_RUNNING} chats are running; wait for one to finish")
        self._store.add_chat_message(chat_id, "user", text)
        self._store.set_chat_state(chat_id, "running")
        self._runs[chat_id] = asyncio.ensure_future(
            self._run(chat_id, text, resume=chat["session_started"])
        )

    async def stop(self, chat_id: str) -> None:
        proc = self._procs.get(chat_id)
        if proc and proc.returncode is None:
            proc.terminate()

    async def close(self) -> None:
        for chat_id in list(self._procs):
            await self.stop(chat_id)
        runs = [run for run in self._runs.values() if not run.done()]
        if runs:
            await asyncio.wait(runs, timeout=10)

    async def _run(self, chat_id: str, text: str, resume: bool) -> None:
        argv = [*self._command, *claude_args(chat_id, resume)]
        got_result = False
        err_text = ""
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=self._cwd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=16 * 1024 * 1024,
            )
        except OSError as err:
            self._fail(chat_id, f"cannot start Claude: {err}")
            return
        self._procs[chat_id] = proc
        assert proc.stdin and proc.stdout and proc.stderr
        stderr = asyncio.ensure_future(proc.stderr.read())
        proc.stdin.write(text.encode())
        proc.stdin.close()
        try:
            async with asyncio.timeout(self._timeout):
                while line := await proc.stdout.readline():
                    got_result |= self._handle(chat_id, line)
                await proc.wait()
        except TimeoutError:
            proc.kill()
            await proc.wait()
            self._fail(chat_id, f"Claude did not finish in {self._timeout / 60:.0f} minutes")
            return
        finally:
            self._procs.pop(chat_id, None)
            with contextlib.suppress(Exception):
                err_text = (await stderr).decode(errors="replace")[-STDERR_TAIL:]
        if proc.returncode != 0 and not got_result:
            reason = "stopped" if proc.returncode in (-15, 143) else f"exit {proc.returncode}"
            detail = err_text.strip().splitlines()[-1] if err_text.strip() else ""
            self._fail(chat_id, f"Claude {reason}. {detail}".strip())
            return
        self._store.set_chat_state(chat_id, "idle")

    def _handle(self, chat_id: str, line: bytes) -> bool:
        """Stores one stream-json event. Returns True for the final result event."""
        try:
            event = json.loads(line)
        except ValueError:
            return False
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            self._store.set_chat_state(chat_id, "running", session_started=True)
        elif kind == "assistant":
            for block in event.get("message", {}).get("content", []):
                if block.get("type") == "text" and block.get("text", "").strip():
                    self._store.add_chat_message(chat_id, "assistant", block["text"])
                elif block.get("type") == "tool_use":
                    self._store.add_chat_message(chat_id, "tool", tool_line(block))
        elif kind == "result":
            if event.get("is_error"):
                self._store.add_chat_message(
                    chat_id, "error", str(event.get("result") or event.get("subtype"))[:2000]
                )
            return True
        return False

    def _fail(self, chat_id: str, message: str) -> None:
        log.warning("chat %s: %s", chat_id, message)
        self._store.add_chat_message(chat_id, "error", message)
        self._store.set_chat_state(chat_id, "idle")
