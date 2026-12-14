"""Claude Code's stream-json protocol: its command line, the lines it reads on stdin and the
shapes of the events it writes."""

from __future__ import annotations

import json
from typing import Any

SCHEDULE_TOOL = "CronCreate"
STREAM_EVENT = b'{"type":"stream_event"'
"""How a partial-answer line starts. It changes only the draft, which a new runner rebuilds."""
NOT_LOGGED_IN = "Not logged in"
LOGIN_HINT = (
    "Claude reads its login from ~/.claude/settings.json, not from your shell. For Bedrock, "
    'put "CLAUDE_CODE_USE_BEDROCK": "1" and AWS_PROFILE in its "env" block. See Run in the README.'
)
SYNTHETIC_MODEL = "<synthetic>"
"""Claude Code writes its own notices, such as a login failure, as messages from this model."""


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
