"""Claude Code sessions on this desktop: the live ones from `claude agents`, and their transcripts.

A transcript is `<projects>/<folder>/<session id>.jsonl`. This module reads only the entries
that a chat page shows: user and assistant messages, the session folder and its titles.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .claude import SYNTHETIC_MODEL, tool_line

log = logging.getLogger(__name__)

SESSION_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
HEAD_BYTES = 256 * 1024
TAIL_BYTES = 512 * 1024
MAX_SESSIONS = 40
MAX_HISTORY = 200
MAX_MESSAGE = 20_000
LIVE_TIMEOUT_S = 15.0
TITLE_KEYS = {"custom-title": "customTitle", "agent-name": "agentName", "ai-title": "aiTitle"}
TITLE_ORDER = ("custom-title", "live-name", "agent-name", "ai-title", "last-prompt", "first-prompt")
REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
MESSAGE_MARKERS = ('"user"', '"assistant"')


@dataclass(frozen=True)
class Session:
    id: str
    cwd: str
    title: str
    subtitle: str
    updated_at: str
    live: bool
    status: str

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "cwd": self.cwd,
            "title": self.title,
            "subtitle": self.subtitle,
            "updated_at": self.updated_at,
            "live": self.live,
            "status": self.status,
        }


@dataclass(frozen=True)
class _Summary:
    cwd: str
    titles: dict[str, str]


def _entries(lines: Iterable[str]) -> Iterable[dict[str, Any]]:
    for line in lines:
        with contextlib.suppress(ValueError):
            entry = json.loads(line)
            if isinstance(entry, dict):
                yield entry


def _user_text(content: Any) -> str:
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text = "\n".join(
            str(b.get("text", ""))
            for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    else:
        return ""
    return REMINDER.sub("", text).strip()


def summarize(path: Path) -> _Summary | None:
    """Reads the head and the tail of a transcript. Returns None when it names no folder."""
    size = path.stat().st_size
    with path.open("rb") as fh:
        if size <= HEAD_BYTES + TAIL_BYTES:
            lines = fh.read().decode(errors="replace").splitlines()
        else:
            head = fh.read(HEAD_BYTES).decode(errors="replace").splitlines()[:-1]
            fh.seek(size - TAIL_BYTES)
            lines = [*head, *fh.read().decode(errors="replace").splitlines()[1:]]
    cwd = ""
    titles: dict[str, str] = {}
    for entry in _entries(lines):
        kind = entry.get("type")
        if not cwd and isinstance(entry.get("cwd"), str):
            cwd = entry["cwd"]
        if kind in TITLE_KEYS and entry.get(TITLE_KEYS[kind]):
            titles[kind] = str(entry[TITLE_KEYS[kind]])
        elif kind == "last-prompt" and entry.get("lastPrompt"):
            titles["last-prompt"] = str(entry["lastPrompt"])
        elif kind == "user" and "first-prompt" not in titles and not entry.get("isMeta"):
            text = _user_text((entry.get("message") or {}).get("content"))
            if text:
                titles["first-prompt"] = text
    return _Summary(cwd=cwd, titles=titles) if cwd else None


def history(path: Path, limit: int = MAX_HISTORY) -> list[tuple[str, str]]:
    """The last `limit` messages of the main thread, as (role, text) with chat roles."""
    out: deque[tuple[str, str]] = deque(maxlen=limit)
    with path.open(encoding="utf-8", errors="replace") as fh:
        lines = (line for line in fh if any(m in line for m in MESSAGE_MARKERS))
        for entry in _entries(lines):
            if entry.get("isSidechain") or entry.get("isMeta") or entry.get("isCompactSummary"):
                continue
            content = (entry.get("message") or {}).get("content")
            if entry.get("type") == "user":
                text = _user_text(content)
                if text:
                    out.append(("user", text[:MAX_MESSAGE]))
            elif entry.get("type") == "assistant" and isinstance(content, list):
                synthetic = (entry.get("message") or {}).get("model") == SYNTHETIC_MODEL
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text" and str(block.get("text", "")).strip():
                        role = "error" if synthetic else "assistant"
                        out.append((role, str(block["text"])[:MAX_MESSAGE]))
                    elif block.get("type") == "tool_use":
                        out.append(("tool", tool_line(block)))
    return list(out)


def _line(text: str) -> str:
    return text.strip().splitlines()[0][:80] if text.strip() else ""


def title(titles: dict[str, str], session_id: str, live_name: str | None = None) -> str:
    """The /rename name first, then the name of the live process, then Claude's own title."""
    names = {**titles, "live-name": live_name or ""}
    for key in TITLE_ORDER:
        if _line(names.get(key, "")):
            return _line(names[key])
    return f"Session {session_id[:8]}"


def subtitle(titles: dict[str, str], shown: str) -> str:
    """Claude's own title of the session, when the shown title is another name."""
    ai_title = _line(titles.get("ai-title", ""))
    return ai_title if ai_title != shown else ""


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="seconds")


class Sessions:
    def __init__(self, projects: Path, claude_command: Sequence[str], cache_s: float = 10.0):
        self._projects = projects
        self._command = list(claude_command)
        self._cache_s = cache_s
        self._summaries: dict[Path, tuple[tuple[float, int], _Summary | None]] = {}
        self._live: tuple[float, dict[str, dict[str, Any]]] = (0.0, {})

    def transcript(self, session_id: str) -> Path | None:
        if not SESSION_ID.match(session_id):
            return None
        return next(iter(sorted(self._projects.glob(f"*/{session_id}.jsonl"))), None)

    async def live(self, fresh: bool = False) -> dict[str, dict[str, Any]]:
        """Live sessions by id. Raises LiveListError when `claude agents` gives no usable answer."""
        at, cached = self._live
        if not fresh and time.monotonic() - at < self._cache_s:
            return cached
        try:
            proc = await asyncio.create_subprocess_exec(
                *self._command,
                "agents",
                "--json",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError as err:
            raise LiveListError(f"cannot run claude agents: {err}") from None
        try:
            async with asyncio.timeout(LIVE_TIMEOUT_S):
                out, _ = await proc.communicate()
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise LiveListError("claude agents did not answer") from None
        try:
            rows = json.loads(out)
        except ValueError:
            raise LiveListError("claude agents did not return JSON") from None
        if proc.returncode != 0 or not isinstance(rows, list):
            raise LiveListError(f"claude agents failed with exit {proc.returncode}")
        live = {str(r["sessionId"]): r for r in rows if isinstance(r, dict) and r.get("sessionId")}
        self._live = (time.monotonic(), live)
        return live

    async def list(self) -> tuple[list[Session], str | None]:
        """Recent sessions, live ones first, and the error when the live list is unknown."""
        try:
            live, error = await self.live(), None
        except LiveListError as err:
            live, error = {}, str(err)
        return await asyncio.to_thread(self._list, live), error

    async def is_live(self, session_id: str) -> bool:
        return session_id in await self.live(fresh=True)

    def _list(self, live: dict[str, dict[str, Any]]) -> list[Session]:
        files = []
        for path in self._projects.glob("*/*.jsonl"):
            with contextlib.suppress(OSError):
                files.append((path.stat().st_mtime, path))
        files.sort(reverse=True)
        found: dict[str, Session] = {}
        for mtime, path in files[:MAX_SESSIONS]:
            summary = self._summary(path)
            if summary is None or not SESSION_ID.match(path.stem):
                continue
            row = live.get(path.stem)
            name = str(row["name"]) if row and row.get("name") else None
            label = title(summary.titles, path.stem, name)
            found[path.stem] = Session(
                id=path.stem,
                cwd=summary.cwd,
                title=label,
                subtitle=subtitle(summary.titles, label),
                updated_at=_iso(mtime),
                live=row is not None,
                status=str(row.get("status", "")) if row else "ended",
            )
        for session_id, row in live.items():
            if session_id not in found and SESSION_ID.match(session_id) and row.get("cwd"):
                found[session_id] = Session(
                    id=session_id,
                    cwd=str(row["cwd"]),
                    title=str(row.get("name") or f"Session {session_id[:8]}"),
                    subtitle="",
                    updated_at=_iso(float(row.get("startedAt", 0)) / 1000),
                    live=True,
                    status=str(row.get("status", "")),
                )
        return sorted(found.values(), key=lambda s: (s.live, s.updated_at), reverse=True)

    def _summary(self, path: Path) -> _Summary | None:
        try:
            stat = path.stat()
        except OSError:
            return None
        key = (stat.st_mtime, stat.st_size)
        cached = self._summaries.get(path)
        if cached and cached[0] == key:
            return cached[1]
        try:
            summary = summarize(path)
        except OSError as err:
            log.warning("cannot read %s: %s", path, err)
            summary = None
        self._summaries[path] = (key, summary)
        return summary

    async def summary(self, session_id: str) -> tuple[Path, _Summary] | None:
        path = self.transcript(session_id)
        if path is None:
            return None
        summary = await asyncio.to_thread(self._summary, path)
        return (path, summary) if summary else None


class LiveListError(RuntimeError):
    """`claude agents` gave no usable answer. The message is safe to show in the UI."""
