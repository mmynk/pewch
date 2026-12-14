"""Runs `codex app-server` for one chat. The app server speaks JSON-RPC and needs the thread id
and the running turn id on each request; this bridge keeps them, so the chat runner writes plain
commands and a later runner can attach to the same process.

    python -m tracker.codex_bridge [--resume THREAD_ID] -- CODEX_COMMAND...

Stdin takes one JSON object per line:

    {"op": "user", "text": "..."}       a message; during a turn Codex adds it to that turn
    {"op": "interrupt"}                 stops the running turn
    {"op": "rewind", "id": "...", "turn": "..."}   forgets that turn and every turn after it

Stdout gives each notification from Codex as it came, and these lines of the bridge's own:

    {"method": "tracker/started", "params": {"threadId": "..."}}
    {"method": "tracker/rewound", "params": {"id": "...", "ok": true, "text": "...", "detail": ""}}
    {"method": "tracker/error", "params": {"message": "...", "busy": false}}

The bridge ends with Codex's exit code. It cannot start the thread: exit 1, reason on stderr.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
from typing import Any

CLIENT = {"name": "tracker", "version": "1"}
THREAD_OPTIONS = {"approvalPolicy": "never", "sandbox": "workspace-write"}
"""No approval prompts, because nobody sees one: Codex writes in the chat folder only, and an
action that needs more is refused."""
REQUEST_TIMEOUT_S = 120.0
LINE_LIMIT = 64 * 1024 * 1024
REFUSED = {"code": -32601, "message": "the tracker answers no requests"}


class CodexError(Exception):
    pass


class Bridge:
    def __init__(self, codex: asyncio.subprocess.Process):
        self.codex = codex
        self.next_id = 0
        self.pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self.thread = ""
        self.turn = ""
        """The running turn's id; empty between turns."""
        self.ended: set[str] = set()
        self.first_text: dict[str, str] = {}
        """The first user message of each turn, by turn id, to put back after a rewind."""

    def emit(self, method: str, params: dict[str, Any]) -> None:
        self.out(json.dumps({"method": method, "params": params}).encode() + b"\n")

    @staticmethod
    def out(line: bytes) -> None:
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()

    def send(self, message: dict[str, Any]) -> None:
        assert self.codex.stdin
        self.codex.stdin.write(json.dumps(message).encode() + b"\n")

    async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """The result of one request. CodexError carries the error message."""
        self.next_id += 1
        future = asyncio.get_running_loop().create_future()
        self.pending[self.next_id] = future
        self.send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        answer = await asyncio.wait_for(future, REQUEST_TIMEOUT_S)
        if "error" in answer:
            raise CodexError(str((answer["error"] or {}).get("message") or answer["error"]))
        return answer.get("result") or {}

    async def read_codex(self) -> None:
        assert self.codex.stdout
        while line := await self.codex.stdout.readline():
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            if "method" not in message:
                future = self.pending.pop(message.get("id"), None)
                if future and not future.done():
                    future.set_result(message)
                continue
            if "id" in message:
                self.send({"jsonrpc": "2.0", "id": message["id"], "error": REFUSED})
                continue
            self.follow(message["method"], message.get("params") or {})
            self.out(line if line.endswith(b"\n") else line + b"\n")
        for future in self.pending.values():
            if not future.done():
                future.set_exception(CodexError("Codex ended"))
        self.pending.clear()

    def follow(self, method: str, params: dict[str, Any]) -> None:
        if method == "turn/started":
            self.turn = str((params.get("turn") or {}).get("id") or "")
        elif method == "turn/completed":
            self.ended.add(str((params.get("turn") or {}).get("id") or ""))
            self.turn = ""
        elif method == "item/started":
            item = params.get("item") or {}
            turn = str(params.get("turnId") or "")
            if item.get("type") == "userMessage" and turn not in self.first_text:
                content = item.get("content") or []
                text = "\n".join(str(c.get("text", "")) for c in content if c.get("type") == "text")
                self.first_text[turn] = text

    async def open(self, resume: str) -> None:
        await self.call("initialize", {"clientInfo": CLIENT})
        self.send({"jsonrpc": "2.0", "method": "initialized"})
        options = {"cwd": os.getcwd(), **THREAD_OPTIONS}
        if resume:
            result = await self.call(
                "thread/resume", {"threadId": resume, "excludeTurns": True, **options}
            )
        else:
            result = await self.call("thread/start", options)
        self.thread = str((result.get("thread") or {}).get("id") or "")
        if not self.thread:
            raise CodexError("Codex gave no thread id")
        self.emit("tracker/started", {"threadId": self.thread})

    async def command(self, op: dict[str, Any]) -> None:
        kind = op.get("op")
        if kind == "user":
            text = str(op.get("text") or "")
            busy = bool(self.turn)
            try:
                result = await self.call(
                    "turn/start",
                    {"threadId": self.thread, "input": [{"type": "text", "text": text}]},
                )
                started = str((result.get("turn") or {}).get("id") or "")
                if not self.turn and started not in self.ended:
                    self.turn = started
            except (CodexError, TimeoutError) as err:
                self.emit("tracker/error", {"message": str(err) or "no answer", "busy": busy})
        elif kind == "interrupt" and self.turn:
            with contextlib.suppress(CodexError, TimeoutError):
                await self.call("turn/interrupt", {"threadId": self.thread, "turnId": self.turn})
        elif kind == "rewind":
            turn = str(op.get("turn") or "")
            answer = {"id": str(op.get("id") or ""), "ok": False, "text": "", "detail": ""}
            try:
                await self.call("thread/revert", {"threadId": self.thread, "beforeTurnId": turn})
                answer.update(ok=True, text=self.first_text.get(turn, ""))
            except (CodexError, TimeoutError) as err:
                answer["detail"] = str(err) or "no answer"
            self.emit("tracker/rewound", answer)

    async def read_commands(self) -> None:
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader(limit=LINE_LIMIT)
        await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
        while line := await reader.readline():
            try:
                op = json.loads(line)
            except ValueError:
                continue
            if isinstance(op, dict):
                await self.command(op)


def parse_args(argv: list[str]) -> tuple[str, list[str]]:
    if "--" not in argv:
        raise SystemExit("usage: python -m tracker.codex_bridge [--resume ID] -- CODEX...")
    split = argv.index("--")
    own, codex = argv[:split], argv[split + 1 :]
    resume = own[own.index("--resume") + 1] if "--resume" in own else ""
    if not codex:
        raise SystemExit("no Codex command")
    return resume, codex


async def run(resume: str, command: list[str]) -> int:
    codex = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        limit=LINE_LIMIT,
    )
    bridge = Bridge(codex)
    reader = asyncio.ensure_future(bridge.read_codex())
    try:
        await bridge.open(resume)
    except (CodexError, TimeoutError) as err:
        print(f"cannot start the Codex thread: {err or 'no answer'}", file=sys.stderr)
        codex.terminate()
        await codex.wait()
        return 1
    commands = asyncio.ensure_future(bridge.read_commands())
    await reader
    commands.cancel()
    return await codex.wait()


def main() -> None:
    resume, command = parse_args(sys.argv[1:])
    sys.exit(asyncio.run(run(resume, command)))


if __name__ == "__main__":
    main()
