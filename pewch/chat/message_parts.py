"""Splits a user message from a transcript into parts that a page can show in its own way.

Claude Code wraps slash commands, shell commands, their output, messages from other sessions
and background task notices in XML-like tags inside the user message. Each known tag becomes
one part. The text between the tags becomes a "text" part. Each "html" value comes from
`safe_html`, so a page can insert it as is. Every other value is plain text.
"""

from __future__ import annotations

import functools
import json
import re
import textwrap
from typing import Any

from ..markup import safe_html
from .uploads import split_files

Part = dict[str, Any]

TAG = re.compile(
    r"<(?P<tag>command-name|command-message|command-args|local-command-stdout|"
    r"local-command-stderr|bash-input|bash-stdout|bash-stderr|teammate-message|"
    r"cross-session-message|agent-message|task-notification|pasted_content|agent-prompt)(?P<attrs>(?:\s+[\w-]+=\"[^\"]*\")*)\s*>"
    r"(?P<body>.*?)</(?P=tag)>",
    re.DOTALL,
)
ATTR = re.compile(r'([\w-]+)="([^"]*)"')
CHILD = re.compile(r"<(?P<tag>[\w-]+)>(?P<body>.*?)</(?P=tag)>", re.DOTALL)
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\[[0-9;]*m")
PEER_INTRO = "Another Claude session sent a message:"
PEER_SENDER = {
    "teammate-message": "teammate_id",
    "cross-session-message": "from-name",
    "agent-message": "from",
}
"""Each tag that wraps a message from another session, and the attribute that names its sender."""
REPORT_START = "The report follows:"
"""Claude Code puts a frame before a subagent's report, and indents each line of the report."""
PEER_NOTES = ("This came from another Claude session", 'That "other Claude session" is')
"""Claude Code adds a note for the model after a message from another session. Each note
starts with one of these."""
INTERRUPTED = {"[Request interrupted by user]", "[Request interrupted by user for tool use]"}
OUTPUT_LABELS = {
    "local-command-stdout": "Output",
    "local-command-stderr": "Errors",
    "bash-stdout": "Output",
    "bash-stderr": "Errors",
}


def _first_line(text: str, limit: int = 160) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:limit]
    return ""


def _text(text: str) -> Part | None:
    text = text.strip()
    if not text or text.startswith(PEER_NOTES):
        return None
    if text in INTERRUPTED:
        return {"kind": "note", "text": "Interrupted"}
    return {"kind": "text", "text": text, "html": safe_html(text)}


def _teammate(tag: str, attrs: dict[str, str], body: str) -> Part:
    body = body.strip()
    sender = attrs.get(PEER_SENDER[tag]) or "another session"
    summary = attrs.get("summary", "")
    if tag == "agent-message" and REPORT_START in body:
        body = textwrap.dedent(body.split(REPORT_START, 1)[1].strip("\n")).strip()
        summary = summary or "Report"
    data: Any = None
    if body.startswith("{"):
        try:
            data = json.loads(body)
        except ValueError:
            data = None
    if isinstance(data, dict):
        sender = str(data.get("from") or sender)
        result = str(data.get("result") or "")
        if data.get("type") == "idle_notification":
            summary = str(data.get("summary") or summary or "Finished its turn")
        else:
            summary = summary or str(data.get("type") or "Message")
        if not result:
            result = "```json\n" + json.dumps(data, indent=2) + "\n```"
        body = result
    return {
        "kind": "teammate",
        "from": sender,
        "summary": summary or _first_line(body),
        "html": safe_html(body) if body else "",
    }


def _task(body: str) -> Part:
    fields = {m["tag"]: m["body"].strip() for m in CHILD.finditer(body)}
    result = fields.get("result", "")
    return {
        "kind": "task",
        "status": fields.get("status", ""),
        "summary": fields.get("summary") or f"Task {fields.get('task-id', '')}".strip(),
        "html": safe_html(result) if result else "",
    }


def agent_prompt(text: str, source: str) -> str:
    """Marks a prompt that the person did not type, such as a scheduled wake-up, so that it
    does not show as their words. Text with a tag of its own keeps that tag."""
    if not text.strip() or TAG.search(text):
        return text
    return f'<agent-prompt source="{re.sub(r"[^\w-]", "", source)}">\n{text}\n</agent-prompt>'


@functools.lru_cache(maxsize=2048)
def user_parts(text: str) -> list[Part]:
    """The result is shared between calls, so a caller must not change it."""
    parts: list[Part] = []
    command: Part | None = None
    at = 0
    text, files = split_files(text)
    for match in TAG.finditer(text):
        between = text[at : match.start()]
        at = match.end()
        tag, body = match["tag"], match["body"]
        attrs = dict(ATTR.findall(match["attrs"] or ""))
        peer_intro = tag in PEER_SENDER and between.strip() == PEER_INTRO
        if not peer_intro and (part := _text(between)):
            parts.append(part)
            command = None
        if tag in ("command-name", "command-message", "command-args"):
            if command is None:
                command = {"kind": "command", "name": "", "args": ""}
                parts.append(command)
            if tag == "command-name":
                command["name"] = body.strip()
            elif tag == "command-args":
                command["args"] = body.strip()
            elif not command["name"]:
                command["name"] = "/" + body.strip()
            continue
        command = None
        if tag in OUTPUT_LABELS:
            output = ANSI.sub("", body).strip()
            if output:
                parts.append({"kind": "output", "label": OUTPUT_LABELS[tag], "text": output})
        elif tag == "bash-input":
            parts.append({"kind": "bash", "text": body.strip()})
        elif tag in PEER_SENDER:
            parts.append(_teammate(tag, attrs, body))
        elif tag == "task-notification":
            parts.append(_task(body))
        elif tag == "agent-prompt":
            body = body.strip()
            parts.append(
                {
                    "kind": "prompt",
                    "source": attrs.get("source", ""),
                    "summary": body.split("\n", 1)[0][:120],
                    "html": safe_html(body),
                }
            )
        elif tag == "pasted_content":
            parts.append({"kind": "pasted", "text": body.strip("\n")})
    if part := _text(text[at:]):
        parts.append(part)
    parts += [{"kind": "file", "name": p.rsplit("/", 1)[-1], "path": p} for p in files]
    return parts
