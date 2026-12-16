"""Codex through its app server. The bridge module runs the server and keeps the thread and turn
ids; this module writes the bridge's commands and reads the notifications that it passes on.

Codex reads its provider, model and login from its own config, ~/.codex/config.toml, so the same
code serves an OpenAI login and a cloud provider such as Bedrock.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .harness import Answer, Busy, Delta, Echo, Event, Notice, Rewound, Started, Tool, TurnEnded

BRIDGE = Path(__file__).with_name("codex_bridge.py")
"""Run as a script: it needs only the standard library, so it works without an installed
package."""
DELTA = b'{"method":"item/agentMessage/delta"'
"""How a partial-answer line starts. It changes only the draft, which a new runner rebuilds."""
LOGIN_HINT = (
    "Run codex login in a terminal on this host. Codex reads its provider from "
    "~/.codex/config.toml: to use a cloud provider such as Bedrock, set model_provider there."
)
MODEL_HINT = (
    "Codex cannot find its model. Set model in ~/.codex/config.toml to a model that your "
    'provider serves, or start pewch with --codex-command "codex -c model=NAME".'
)
INTERRUPTED = "Interrupted"
SHELL_WRAPPER = re.compile(r"^\S*sh -l?c '(.*)'$", re.DOTALL)
"""Codex runs each command through a login shell; the chat shows the command inside it."""


def command_line(op: str, **fields: Any) -> bytes:
    return (json.dumps({"op": op, **fields}) + "\n").encode()


def first_line(text: str) -> str:
    return text.strip().splitlines()[0] if text.strip() else ""


def tool_line(item: dict[str, Any]) -> str:
    """The item as "Name detail" in the names that the chat page knows, or "" for an item that
    is not a tool call."""
    kind = item.get("type")
    if kind == "commandExecution":
        command = str(item.get("command") or "")
        inner = SHELL_WRAPPER.match(command)
        line = f"Bash {first_line(inner.group(1) if inner else command)}"
    elif kind == "fileChange":
        changes = item.get("changes") or []
        paths = [str(c.get("path", "")) for c in changes]
        more = f" and {len(paths) - 1} more" if len(paths) > 1 else ""
        line = f"Edit {paths[0]}{more}" if paths else "Edit"
    elif kind == "mcpToolCall":
        line = f"mcp__{item.get('server', '')}__{item.get('tool', '')}"
    elif kind == "dynamicToolCall":
        line = str(item.get("tool") or "tool")
    elif kind == "collabAgentToolCall":
        line = f"Agent {first_line(str(item.get('prompt') or ''))}"
    elif kind == "webSearch":
        line = f"WebSearch {item.get('query') or ''}"
    elif kind == "imageView":
        line = f"Read {item.get('path') or ''}"
    else:
        return ""
    return line.strip()[:300]


def hint(error: dict[str, Any]) -> str:
    info = error.get("codexErrorInfo")
    if isinstance(info, dict):
        status = next((v.get("httpStatusCode") for v in info.values() if isinstance(v, dict)), 0)
        info = {401: "unauthorized", 403: "unauthorized", 404: "modelNotFound"}.get(status)
    if info == "unauthorized":
        return LOGIN_HINT
    if info == "modelNotFound":
        return MODEL_HINT
    return ""


def parse(line: bytes) -> list[Event]:
    try:
        message = json.loads(line)
    except ValueError:
        return []
    if not isinstance(message, dict):
        return []
    method, params = message.get("method"), message.get("params") or {}
    item = params.get("item") or {}
    if method == "pewch/started":
        return [Started(str(params.get("threadId") or ""))]
    if method == "pewch/rewound":
        return [
            Rewound(
                str(params.get("id") or ""),
                bool(params.get("ok")),
                str(params.get("text") or ""),
                str(params.get("detail") or ""),
            )
        ]
    if method == "pewch/error":
        text = str(params.get("message") or "Codex refused the message")
        return [Notice(text)] if params.get("busy") else [Notice(text), TurnEnded(text)]
    if method == "turn/started":
        return [Busy()]
    if method == "item/agentMessage/delta":
        return [Busy(), Delta(str(params.get("delta") or ""))]
    if method == "item/started" and item.get("type") == "userMessage":
        return [Busy(), Echo(str(params.get("turnId") or ""))]
    if method == "item/started":
        shown = tool_line(item)
        return [Busy(), Tool(shown)] if shown else []
    if method == "item/completed" and item.get("type") == "agentMessage":
        text = str(item.get("text") or "")
        return [Busy(), Answer(text)] if text.strip() else []
    if method == "error" and not params.get("willRetry"):
        error = params.get("error") or {}
        return [Notice(str(error.get("message") or "Codex failed"), hint(error))]
    if method == "turn/completed":
        turn = params.get("turn") or {}
        status = turn.get("status")
        if status == "interrupted":
            return [TurnEnded(INTERRUPTED)]
        if status == "failed":
            return [TurnEnded(str((turn.get("error") or {}).get("message") or "Codex failed"))]
        return [TurnEnded()]
    return []


class Codex:
    name = "codex"
    label = "Codex"

    def __init__(self, command: Sequence[str] = ("codex",)):
        self.command = list(command)

    def launch(self, session_id: str, resume: bool, fork_from: str | None) -> list[str]:
        if fork_from:
            raise OSError("a Codex chat cannot branch from a session")
        session = ["--resume", session_id] if resume else []
        bridge = [sys.executable, "-I", str(BRIDGE), *session]
        return [*bridge, "--", *self.command, "app-server"]

    def user(self, text: str) -> bytes:
        return command_line("user", text=text)

    def interrupt(self, request_id: str) -> bytes:
        return command_line("interrupt")

    def rewind(self, request_id: str, ref: str) -> bytes | None:
        return command_line("rewind", id=request_id, turn=ref)

    def title(self, request_id: str, description: str) -> bytes | None:
        return None

    def parse(self, line: bytes) -> list[Event]:
        return parse(line)

    def draft_only(self, line: bytes) -> bool:
        return line.startswith(DELTA)
