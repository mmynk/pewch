"""Claude Code's stream-json protocol: its command line, the lines it reads on stdin and the
shapes of the events it writes.

A process gets the same tools and settings as a terminal session, in auto mode with no
permission prompts: an action that needs an approval is refused, because nobody sees a prompt.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from .harness import (
    Answer,
    Busy,
    Delta,
    Echo,
    Event,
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

STREAM_EVENT = b'{"type":"stream_event"'
"""How a partial-answer line starts. It changes only the draft, which a new runner rebuilds."""
NOT_LOGGED_IN = "Not logged in"
LOGIN_HINT = (
    "Run claude once in a terminal on this host and log in. Claude reads its settings from "
    "~/.claude/settings.json, not from your shell: to use a cloud provider such as Bedrock, put "
    'its variables, for example "CLAUDE_CODE_USE_BEDROCK": "1" and AWS_PROFILE, in the "env" '
    "block there. See Run in the README."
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


def _source(event: dict[str, Any]) -> str:
    origin = event.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else None
    return str(kind or event.get("turnOrigin") or ("synthetic" if event.get("isSynthetic") else ""))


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


def title_line(request_id: str, description: str) -> bytes:
    """Asks Claude to name the session. Claude also writes the name into its transcript, so
    the terminal shows it too."""
    request = {
        "type": "control_request",
        "request_id": request_id,
        "request": {
            "subtype": "generate_session_title",
            "description": description,
            "persist": True,
        },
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


def parse(line: bytes) -> list[Event]:
    """The events in one line of Claude's output. A subagent's steps carry
    parent_tool_use_id; they are not the chat's own turn, so they give no event."""
    try:
        event = json.loads(line)
    except ValueError:
        return []
    if not isinstance(event, dict):
        return []
    kind, subtype = event.get("type"), event.get("subtype")
    if kind in ("assistant", "stream_event") and event.get("parent_tool_use_id"):
        return []
    if kind == "system" and subtype == "init":
        return [Started()]
    if kind == "system" and subtype == "background_tasks_changed":
        tasks = event.get("tasks") or []
        return [Tasks({str(t.get("task_id")): task_view(t) for t in tasks})]
    if kind == "system" and subtype == "task_progress":
        return [Progress(str(event.get("task_id")), str(event.get("description") or ""))]
    if kind == "stream_event":
        delta = event.get("event", {}).get("delta", {})
        text = str(delta.get("text", "")) if delta.get("type") == "text_delta" else ""
        return [Busy(), Delta(text)] if text else [Busy()]
    if kind == "assistant":
        if event.get("local_command_run"):
            return [Busy(), *_local_command(event.get("message", {}))]
        return [Busy(), *_blocks(event.get("message", {}))]
    if kind == "user" and event.get("isReplay"):
        external = bool(event.get("origin") or event.get("isSynthetic"))
        text = message_text(event) if external else ""
        return [Busy(), Echo(str(event.get("uuid") or ""), text, external, _source(event))]
    if kind == "user":
        return _job_change(event.get("tool_use_result"))
    if kind == "control_response":
        response = event.get("response") or {}
        answer = response.get("response") or {}
        if isinstance(answer.get("title"), str):
            return [Titled(answer["title"])] if answer["title"].strip() else []
        return [
            Rewound(
                str(response.get("request_id") or ""),
                bool(answer.get("rewound")),
                str(answer.get("prefillText") or ""),
                json.dumps(answer),
            )
        ]
    if kind == "result":
        error = str(event.get("result") or event.get("subtype")) if event.get("is_error") else ""
        denials = event.get("permission_denials") or []
        return [TurnEnded(error, [blocked_line(d) for d in denials])]
    return []


def _job_change(result: Any) -> list[Event]:
    """The result of a tool that schedules or cancels a prompt. A cancel gives only the id."""
    if not isinstance(result, dict) or not isinstance(result.get("id"), str):
        return []
    if result.keys() == {"id"}:
        return [Unscheduled(result["id"])]
    if "nextFireAt" not in result or "recurring" not in result:
        return []
    if not result["recurring"]:
        return [Scheduled(result["id"], result["nextFireAt"] / 1000)]
    age = result.get("maxAgeMs")
    return [Scheduled(result["id"], (result["nextFireAt"] + age) / 1000 if age else None)]


def _local_command(message: dict[str, Any]) -> list[Event]:
    """Claude Code answers a command such as /model by itself, and does not replay the message
    that held it. The answer therefore also counts as the echo of that message."""
    return [Echo(""), Answer(message_text({"message": message}))]


def _blocks(message: dict[str, Any]) -> list[Event]:
    synthetic = message.get("model") == SYNTHETIC_MODEL
    events: list[Event] = []
    for block in message.get("content", []):
        if block.get("type") == "text" and block.get("text", "").strip():
            text = block["text"]
            if synthetic:
                events.append(Notice(text, LOGIN_HINT if text.startswith(NOT_LOGGED_IN) else ""))
            else:
                events.append(Answer(text))
        elif block.get("type") == "tool_use":
            events.append(Tool(tool_line(block)))
    return events


class Claude:
    name = "claude"
    label = "Claude"

    def __init__(self, command: Sequence[str] = ("claude",)):
        self.command = list(command)

    def launch(self, session_id: str, resume: bool, fork_from: str | None) -> list[str]:
        return [*self.command, *claude_args(session_id, resume, fork_from)]

    def user(self, text: str) -> bytes:
        return user_line(text)

    def interrupt(self, request_id: str) -> bytes:
        return interrupt_line(request_id)

    def rewind(self, request_id: str, ref: str) -> bytes | None:
        return rewind_line(request_id, ref)

    def title(self, request_id: str, description: str) -> bytes | None:
        return title_line(request_id, description)

    def parse(self, line: bytes) -> list[Event]:
        return parse(line)

    def draft_only(self, line: bytes) -> bool:
        return line.startswith(STREAM_EVENT)
