"""SQLite store for task rows, their change history and the last state of each review."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .model import Task
from .reviews import ReviewState

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT NOT NULL,
    project TEXT NOT NULL,
    data TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project, id)
);
CREATE TABLE IF NOT EXISTS history (
    project TEXT NOT NULL,
    id TEXT NOT NULL,
    at TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS review_state (
    id TEXT PRIMARY KEY,
    data TEXT,
    fetched_at TEXT,
    error TEXT,
    error_at TEXT
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chats (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    session_started INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'idle',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    cwd TEXT,
    fork_from TEXT,
    revision INTEGER NOT NULL DEFAULT 0,
    harness TEXT NOT NULL DEFAULT 'claude',
    session_id TEXT
);
CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL,
    at TEXT NOT NULL,
    role TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chat_messages_by_chat ON chat_messages (chat_id, id);
CREATE TABLE IF NOT EXISTS chat_sends (
    chat_id TEXT NOT NULL,
    send_id TEXT NOT NULL,
    at TEXT NOT NULL,
    PRIMARY KEY (chat_id, send_id)
);
"""

SENDS_KEPT = timedelta(days=1)

# Messages that another agent wrote, which Claude Code shows in the user role.
MACHINE_TEXT = (
    "<task-notification*",
    "<agent-message*",
    "<cross-session-message*",
    "<teammate-message*",
    "<agent-prompt*",
    "Another Claude session sent a message:*",
)


def _searchable(row: str = "") -> str:
    """The SQL test for a message that search covers: what the person and the agent wrote."""
    machine = " OR ".join(f"{row}text GLOB '{pattern}'" for pattern in MACHINE_TEXT)
    return f"({row}role = 'assistant' OR ({row}role = 'user' AND NOT ({machine})))"


# The index keeps no copy of the text, and the prefix lists keep a search for one to three
# letters fast. The view, both triggers and the rebuild must cover the same rows, or the index
# and the messages stop matching.
SEARCH_SCHEMA = (
    f"CREATE VIEW chat_searchable AS SELECT id, text FROM chat_messages WHERE {_searchable()}",
    "CREATE VIRTUAL TABLE chat_search USING fts5("
    "text, content='chat_searchable', content_rowid='id', prefix='1 2 3')",
    "CREATE TRIGGER chat_search_add AFTER INSERT ON chat_messages"
    f" WHEN {_searchable('new.')} BEGIN"
    " INSERT INTO chat_search (rowid, text) VALUES (new.id, new.text); END",
    "CREATE TRIGGER chat_search_remove AFTER DELETE ON chat_messages"
    f" WHEN {_searchable('old.')} BEGIN"
    " INSERT INTO chat_search (chat_search, rowid, text) VALUES ('delete', old.id, old.text);"
    " END",
    "INSERT INTO chat_search (chat_search) VALUES ('rebuild')",
)
SEARCH_DEPTH = 1000
"""How many of the newest matching messages a search looks at, which bounds its time."""
MAX_FOUND_CHATS = 30
HITS_PER_CHAT = 3
HIT_START, HIT_END = "\x02", "\x03"

TASK_FIELDS = frozenset(f.name for f in fields(Task))
CHAT_ROLES = ("user", "assistant", "tool", "error")
# What arrived after the last message the reader saw: 2 for an error, 1 for a reply, else 0.
UNREAD = (
    "CASE WHEN EXISTS (SELECT 1 FROM chat_messages m WHERE m.chat_id = chats.id"
    " AND m.id > chats.read_id AND m.role = 'error') THEN 2"
    " WHEN EXISTS (SELECT 1 FROM chat_messages m WHERE m.chat_id = chats.id"
    " AND m.id > chats.read_id AND m.role = 'assistant') THEN 1 ELSE 0 END"
)
# Archived, and no message came after the archive.
ARCHIVED = (
    "archived_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM chat_messages m"
    " WHERE m.chat_id = chats.id AND m.id > chats.archived_id)"
)
CHAT_COLUMNS = (
    "id, title, session_started, state, created_at, updated_at, cwd, fork_from, revision,"
    f" harness, session_id, {ARCHIVED}, {UNREAD}"
)
UNREAD_KINDS = {2: "problem", 1: "reply"}


def _plain(text: str) -> str:
    """One line of text without the Markdown marks for bold, code and tables."""
    return re.sub(r"[\s|]+", " ", re.sub(r"[*`]+", "", text))


def first_line(text: str) -> str:
    """The title that a chat takes from its first message until the agent names it."""
    return text.strip().splitlines()[0][:80] if text.strip() else ""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def now_fine() -> str:
    """The sort time of a chat. Two chats in the same second still keep their order."""
    return datetime.now(UTC).isoformat(timespec="microseconds")


@dataclass(frozen=True)
class StoredTask:
    task: Task
    updated_at: str


@dataclass(frozen=True)
class StoredReview:
    state: ReviewState | None
    fetched_at: str | None
    error: str | None
    error_at: str | None


class Store:
    """Every write that changes a row bumps one version number, and listeners hear the new value."""

    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        added = self._add_columns(
            "chats",
            {
                "cwd": "TEXT",
                "fork_from": "TEXT",
                "revision": "INTEGER NOT NULL DEFAULT 0",
                "harness": "TEXT NOT NULL DEFAULT 'claude'",
                "session_id": "TEXT",
                "read_id": "INTEGER NOT NULL DEFAULT 0",
                "archived_id": "INTEGER",
                "asked_at": "TEXT",
            },
        )
        if "asked_at" in added:
            self._db.execute(
                "UPDATE chats SET asked_at = COALESCE((SELECT MAX(at) FROM chat_messages m"
                " WHERE m.chat_id = chats.id AND m.role = 'user' AND m.text NOT LIKE '<%'),"
                " created_at)"
            )
        if "read_id" in added:
            # Chats from before read state existed start read, so the list does not light up.
            self._db.execute(
                "UPDATE chats SET read_id = (SELECT COALESCE(MAX(id), 0) FROM chat_messages m"
                " WHERE m.chat_id = chats.id)"
            )
        self._add_search()
        self._listeners: list[Callable[[int], None]] = []

    def close(self) -> None:
        self._db.close()

    def _add_columns(self, table: str, columns: dict[str, str]) -> list[str]:
        """Adds each column that a database made by an older version lacks, and names them."""
        have = {row[1] for row in self._db.execute(f"PRAGMA table_info({table})")}
        added = [name for name in columns if name not in have]
        for name in added:
            self._db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {columns[name]}")
        return added

    def _add_search(self) -> None:
        """Builds the search index once, in one transaction, so it never misses a message."""
        with self._transaction():
            if not self._db.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'chat_search'"
            ).fetchone():
                for statement in SEARCH_SCHEMA:
                    self._db.execute(statement)

    def on_change(self, listener: Callable[[int], None]) -> None:
        self._listeners.append(listener)

    @property
    def version(self) -> int:
        row = self._db.execute("SELECT value FROM meta WHERE key = 'version'").fetchone()
        return int(row[0]) if row else 0

    def upsert_tasks(self, tasks: Iterable[Task]) -> int:
        changed = 0
        at = now()
        with self._transaction():
            for task in tasks:
                data = json.dumps(task.to_json(), sort_keys=True)
                row = self._db.execute(
                    "SELECT data FROM tasks WHERE project = ? AND id = ?", (task.project, task.id)
                ).fetchone()
                if row and row[0] == data:
                    continue
                self._db.execute(
                    "INSERT INTO tasks (id, project, data, updated_at) VALUES (?, ?, ?, ?)"
                    " ON CONFLICT (project, id) DO UPDATE SET data = excluded.data,"
                    " updated_at = excluded.updated_at",
                    (task.id, task.project, data, at),
                )
                self._db.execute(
                    "INSERT INTO history (project, id, at, data) VALUES (?, ?, ?, ?)",
                    (task.project, task.id, at, data),
                )
                changed += 1
            if changed:
                self._bump()
        self._notify_if(changed)
        return changed

    def tasks(self) -> list[StoredTask]:
        rows = self._db.execute("SELECT data, updated_at FROM tasks ORDER BY project, id")
        return [StoredTask(_task(json.loads(data)), updated_at) for data, updated_at in rows]

    def history(self, project: str, task_id: str) -> list[tuple[str, dict[str, Any]]]:
        rows = self._db.execute(
            "SELECT at, data FROM history WHERE project = ? AND id = ? ORDER BY rowid",
            (project, task_id),
        )
        return [(at, json.loads(data)) for at, data in rows]

    def set_review_state(self, state: ReviewState) -> bool:
        data = json.dumps(state.to_json(), sort_keys=True)
        with self._transaction():
            row = self._db.execute("SELECT data, error FROM review_state WHERE id = ?", (state.id,))
            old = row.fetchone()
            self._db.execute(
                "INSERT INTO review_state (id, data, fetched_at, error, error_at)"
                " VALUES (?, ?, ?, NULL, NULL) ON CONFLICT (id) DO UPDATE SET"
                " data = excluded.data, fetched_at = excluded.fetched_at,"
                " error = NULL, error_at = NULL",
                (state.id, data, now()),
            )
            changed = old is None or old[0] != data or old[1] is not None
            if changed:
                self._bump()
        self._notify_if(changed)
        return changed

    def set_review_error(self, review_id: str, error: str) -> bool:
        """Keeps the last good state, so the UI shows it next to the error."""
        with self._transaction():
            old = self._db.execute(
                "SELECT error FROM review_state WHERE id = ?", (review_id,)
            ).fetchone()
            self._db.execute(
                "INSERT INTO review_state (id, error, error_at) VALUES (?, ?, ?)"
                " ON CONFLICT (id) DO UPDATE SET error = excluded.error,"
                " error_at = excluded.error_at",
                (review_id, error, now()),
            )
            changed = old is None or old[0] != error
            if changed:
                self._bump()
        self._notify_if(changed)
        return changed

    def review_states(self) -> dict[str, StoredReview]:
        rows = self._db.execute("SELECT id, data, fetched_at, error, error_at FROM review_state")
        return {
            review_id: StoredReview(
                ReviewState.from_json(json.loads(data)) if data else None,
                fetched_at,
                error,
                error_at,
            )
            for review_id, data, fetched_at, error, error_at in rows
        }

    def create_chat(
        self,
        chat_id: str,
        title: str = "",
        cwd: str | None = None,
        fork_from: str | None = None,
        session_started: bool = False,
        harness: str = "claude",
    ) -> None:
        at = now()
        with self._transaction():
            self._db.execute(
                "INSERT INTO chats (id, title, session_started, created_at, updated_at, asked_at,"
                " cwd, fork_from, harness) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (chat_id, title, int(session_started), at, at, now_fine(), cwd, fork_from, harness),
            )
            self._bump()
        self._notify_if(True)

    def set_chat_cwd(self, chat_id: str, cwd: str) -> bool:
        """Moves a chat to another folder. False once its session has started, or for a branch,
        because Claude finds a session only in the folder where it began."""
        with self._transaction():
            moved = self._db.execute(
                "UPDATE chats SET cwd = ? WHERE id = ? AND session_started = 0"
                " AND fork_from IS NULL",
                (cwd, chat_id),
            ).rowcount
            if moved:
                self._bump()
        self._notify_if(bool(moved))
        return bool(moved)

    def delete_chat(self, chat_id: str) -> None:
        with self._transaction():
            self._db.execute("DELETE FROM chat_messages WHERE chat_id = ?", (chat_id,))
            self._db.execute("DELETE FROM chat_sends WHERE chat_id = ?", (chat_id,))
            self._db.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
            self._bump()
        self._notify_if(True)

    def replace_chat_messages(self, chat_id: str, messages: Iterable[tuple[str, str]]) -> None:
        rows = [(chat_id, now(), role, text) for role, text in messages]
        if any(role not in CHAT_ROLES for _, _, role, _ in rows):
            raise ValueError("unknown chat role")
        with self._transaction():
            self._db.execute("DELETE FROM chat_messages WHERE chat_id = ?", (chat_id,))
            self._db.executemany(
                "INSERT INTO chat_messages (chat_id, at, role, text) VALUES (?, ?, ?, ?)", rows
            )
            self._db.execute(
                "UPDATE chats SET updated_at = ?, asked_at = ? WHERE id = ?",
                (now(), now_fine(), chat_id),
            )
            self._revise(chat_id)
            self._bump()
        self._notify_if(True)

    def chats(self) -> list[dict[str, Any]]:
        """Newest first by the last message from the person, so an agent at work does not move
        its chat."""
        rows = self._db.execute(
            f"SELECT {CHAT_COLUMNS} FROM chats ORDER BY asked_at DESC, rowid DESC"
        )
        return [_chat(row) for row in rows]

    def chat(self, chat_id: str) -> dict[str, Any] | None:
        row = self._db.execute(
            f"SELECT {CHAT_COLUMNS} FROM chats WHERE id = ?",
            (chat_id,),
        ).fetchone()
        return _chat(row) if row else None

    def chat_messages(
        self,
        chat_id: str,
        before: int | None = None,
        after: int | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Messages in order. With a limit, the newest that many, older than before and newer
        than after."""
        where, args = "chat_id = ?", [chat_id]
        if before is not None:
            where, args = where + " AND id < ?", [*args, before]
        if after is not None:
            where, args = where + " AND id > ?", [*args, after]
        rows = self._db.execute(
            f"SELECT id, at, role, text FROM chat_messages WHERE {where} ORDER BY id DESC LIMIT ?",
            (*args, -1 if limit is None else limit),
        ).fetchall()
        return [{"id": i, "at": at, "role": role, "text": text} for i, at, role, text in rows[::-1]]

    def search_chats(self, query: str) -> list[dict[str, Any]]:
        """The chats whose title or messages hold every word of the query, or a longer word
        that starts with it. Title matches come first, then the newest message. Each chat has
        its newest hits, as text parts where every second part is a match."""
        words = query.replace("\0", " ").split()
        if not any(c.isalnum() for c in query):
            return []
        match = " ".join('"' + word.replace('"', '""') + '"*' for word in words)
        chats = {
            chat_id: {
                "id": chat_id,
                "title": title or "New chat",
                "harness": harness,
                "updated_at": updated_at,
            }
            for chat_id, title, harness, updated_at in self._db.execute(
                "SELECT id, title, harness, updated_at FROM chats ORDER BY asked_at DESC"
            )
        }
        found: dict[str, list[int]] = {
            chat_id: []
            for chat_id, chat in chats.items()
            if all(word.casefold() in chat["title"].casefold() for word in words)
        }
        for message_id, chat_id in self._db.execute(
            "SELECT m.id, m.chat_id FROM (SELECT rowid AS id FROM chat_search"
            " WHERE chat_search MATCH ? ORDER BY rowid DESC LIMIT ?) hit"
            " JOIN chat_messages m ON m.id = hit.id ORDER BY m.id DESC",
            (match, SEARCH_DEPTH),
        ):
            hits = found.setdefault(chat_id, [])
            if len(hits) < HITS_PER_CHAT:
                hits.append(message_id)
        shown = list(found.items())[:MAX_FOUND_CHATS]
        snippets = self._snippets(match, [hit for _, hits in shown for hit in hits])
        return [
            {**chats[chat_id], "hits": [{"id": hit, "parts": snippets[hit]} for hit in hits]}
            for chat_id, hits in shown
        ]

    def _snippets(self, match: str, message_ids: list[int]) -> dict[int, list[str]]:
        """Reads every snippet in one pass, because each new pass repeats the whole match. The
        plus keeps SQLite from turning the list of ids into one pass for each id."""
        rows = self._db.execute(
            "SELECT rowid, snippet(chat_search, 0, ?, ?, '…', 12) FROM chat_search"
            " WHERE chat_search MATCH ? AND rowid >= ?"
            " AND +rowid IN (SELECT value FROM json_each(?))",
            (HIT_START, HIT_END, match, min(message_ids, default=0), json.dumps(message_ids)),
        )
        return {
            message_id: re.split(f"[{HIT_START}{HIT_END}]", _plain(snippet))
            for message_id, snippet in rows
        }

    def has_messages(self, chat_id: str) -> bool:
        row = self._db.execute(
            "SELECT 1 FROM chat_messages WHERE chat_id = ? LIMIT 1", (chat_id,)
        ).fetchone()
        return row is not None

    def has_older_messages(self, chat_id: str, message_id: int) -> bool:
        row = self._db.execute(
            "SELECT 1 FROM chat_messages WHERE chat_id = ? AND id < ? LIMIT 1",
            (chat_id, message_id),
        ).fetchone()
        return row is not None

    def add_chat_message(
        self, chat_id: str, role: str, text: str, asked: bool | None = None
    ) -> int:
        """Returns the id of the new message. A user message comes from the person unless
        asked is False, as for a task report that the agent shows in the user role."""
        if role not in CHAT_ROLES:
            raise ValueError(f"unknown chat role {role!r}")
        at = now()
        with self._transaction():
            message_id = self._db.execute(
                "INSERT INTO chat_messages (chat_id, at, role, text) VALUES (?, ?, ?, ?)",
                (chat_id, at, role, text),
            ).lastrowid
            self._db.execute(
                "UPDATE chats SET updated_at = ?,"
                " asked_at = CASE WHEN ? THEN ? ELSE asked_at END,"
                " title = CASE WHEN title = '' AND ? = 'user' THEN ? ELSE title END"
                " WHERE id = ?",
                (
                    at,
                    role == "user" if asked is None else asked,
                    now_fine(),
                    role,
                    first_line(text),
                    chat_id,
                ),
            )
            self._bump()
        self._notify_if(True)
        assert message_id is not None
        return message_id

    def add_send(self, chat_id: str, send_id: str) -> None:
        """Records that the agent has the message that a page sent under this id."""
        old = (datetime.now(UTC) - SENDS_KEPT).isoformat(timespec="seconds")
        with self._transaction():
            self._db.execute("DELETE FROM chat_sends WHERE at < ?", (old,))
            self._db.execute(
                "INSERT OR IGNORE INTO chat_sends (chat_id, send_id, at) VALUES (?, ?, ?)",
                (chat_id, send_id, now()),
            )

    def has_send(self, chat_id: str, send_id: str) -> bool:
        row = self._db.execute(
            "SELECT 1 FROM chat_sends WHERE chat_id = ? AND send_id = ?", (chat_id, send_id)
        ).fetchone()
        return row is not None

    def delete_chat_message(self, chat_id: str, message_id: int) -> bool:
        with self._transaction():
            gone = self._db.execute(
                "DELETE FROM chat_messages WHERE chat_id = ? AND id = ?", (chat_id, message_id)
            ).rowcount
            if gone:
                self._revise(chat_id)
                self._bump()
        self._notify_if(bool(gone))
        return bool(gone)

    def set_chat_session(self, chat_id: str, session_id: str) -> None:
        """Keeps the id that the agent gave the chat's session."""
        with self._transaction():
            self._db.execute("UPDATE chats SET session_id = ? WHERE id = ?", (session_id, chat_id))

    def user_texts_with(self, fragment: str) -> list[tuple[str, str]]:
        """The chat id and text of each user message that holds fragment."""
        return self._db.execute(
            "SELECT chat_id, text FROM chat_messages WHERE role = 'user' AND instr(text, ?) > 0",
            (fragment,),
        ).fetchall()

    def first_user_text(self, chat_id: str) -> str:
        row = self._db.execute(
            "SELECT text FROM chat_messages WHERE chat_id = ? AND role = 'user'"
            " ORDER BY id LIMIT 1",
            (chat_id,),
        ).fetchone()
        return row[0] if row else ""

    def set_chat_title(self, chat_id: str, title: str) -> None:
        with self._transaction():
            changed = self._db.execute(
                "UPDATE chats SET title = ? WHERE id = ? AND title != ?", (title, chat_id, title)
            ).rowcount
            if changed:
                self._bump()
        self._notify_if(changed)

    def archive_chat(self, chat_id: str, archived: bool) -> None:
        """An archived chat stays in the archive until a message comes after its last one."""
        with self._transaction():
            self._db.execute(
                "UPDATE chats SET archived_id = CASE WHEN ? THEN (SELECT COALESCE(MAX(id), 0)"
                " FROM chat_messages m WHERE m.chat_id = chats.id) END WHERE id = ?",
                (archived, chat_id),
            )
            self._bump()
        self._notify_if(True)

    def mark_read(self, chat_id: str, message_id: int) -> None:
        """The reader saw every message up to message_id. Read state never moves back."""
        with self._transaction():
            changed = self._db.execute(
                "UPDATE chats SET read_id = ? WHERE id = ? AND read_id < ?",
                (message_id, chat_id, message_id),
            ).rowcount
            if changed:
                self._bump()
        self._notify_if(changed)

    def mark_asked(self, chat_id: str) -> None:
        """Moves the chat to the top of the list, for a message from the person that waits."""
        with self._transaction():
            self._db.execute("UPDATE chats SET asked_at = ? WHERE id = ?", (now_fine(), chat_id))
            self._bump()
        self._notify_if(True)

    def set_chat_state(self, chat_id: str, state: str, session_started: bool | None = None) -> None:
        with self._transaction():
            self._db.execute("UPDATE chats SET state = ? WHERE id = ?", (state, chat_id))
            if session_started is not None:
                self._db.execute(
                    "UPDATE chats SET session_started = ? WHERE id = ?",
                    (int(session_started), chat_id),
                )
            self._bump()
        self._notify_if(True)

    def get_meta(self, key: str) -> str | None:
        row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self._db.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def _bump(self) -> None:
        self._db.execute(
            "INSERT INTO meta (key, value) VALUES ('version', '1')"
            " ON CONFLICT (key) DO UPDATE SET value = CAST(value AS INTEGER) + 1"
        )

    def _revise(self, chat_id: str) -> None:
        """Marks a change to messages that a page already shows, so it loads them again."""
        self._db.execute("UPDATE chats SET revision = revision + 1 WHERE id = ?", (chat_id,))

    def _notify_if(self, changed: Any) -> None:
        if changed:
            version = self.version
            for listener in self._listeners:
                listener(version)

    def _transaction(self) -> _Transaction:
        return _Transaction(self._db)


class _Transaction:
    def __init__(self, db: sqlite3.Connection):
        self._db = db

    def __enter__(self) -> None:
        self._db.execute("BEGIN IMMEDIATE")

    def __exit__(self, exc_type: Any, *_: Any) -> None:
        self._db.execute("ROLLBACK" if exc_type else "COMMIT")


def _chat(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        chat_id,
        title,
        started,
        state,
        created_at,
        updated_at,
        cwd,
        fork_from,
        revision,
        harness,
        session_id,
        archived,
        unread,
    ) = row
    return {
        "id": chat_id,
        "title": title or "New chat",
        "session_started": bool(started),
        "state": state,
        "created_at": created_at,
        "updated_at": updated_at,
        "cwd": cwd,
        "fork_from": fork_from,
        "revision": revision,
        "harness": harness,
        # An agent that takes the runner's id for a new session stores none of its own.
        "session_id": session_id or chat_id,
        "archived": bool(archived),
        "unread": UNREAD_KINDS.get(unread, ""),
    }


def _task(data: dict[str, Any]) -> Task:
    """A stored row. A key that Task no longer has is dropped; the next import or sync fills
    the row again."""
    data = {k: v for k, v in data.items() if k in TASK_FIELDS}
    data["reviews"] = tuple(data.get("reviews", ()))
    data["blocked_by"] = tuple(data["blocked_by"])
    return Task(**data)
