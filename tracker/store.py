"""SQLite store for task rows, their change history and the last review state of each review."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .codereview import CrState
from .model import Task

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
    review_id TEXT PRIMARY KEY,
    data TEXT,
    fetched_at TEXT,
    error TEXT,
    error_at TEXT
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class StoredTask:
    task: Task
    updated_at: str


@dataclass(frozen=True)
class StoredReview:
    state: CrState | None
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
        self._listeners: list[Callable[[int], None]] = []

    def close(self) -> None:
        self._db.close()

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

    def set_review_state(self, state: CrState) -> bool:
        data = json.dumps(state.to_json(), sort_keys=True)
        with self._transaction():
            row = self._db.execute("SELECT data, error FROM review_state WHERE review_id = ?", (state.review_id,))
            old = row.fetchone()
            self._db.execute(
                "INSERT INTO review_state (review_id, data, fetched_at, error, error_at)"
                " VALUES (?, ?, ?, NULL, NULL) ON CONFLICT (review_id) DO UPDATE SET"
                " data = excluded.data, fetched_at = excluded.fetched_at,"
                " error = NULL, error_at = NULL",
                (state.review_id, data, now()),
            )
            changed = old is None or old[0] != data or old[1] is not None
            if changed:
                self._bump()
        self._notify_if(changed)
        return changed

    def set_review_error(self, review_id: str, error: str) -> bool:
        """Keeps the last good state, so the UI shows it next to the error."""
        with self._transaction():
            old = self._db.execute("SELECT error FROM review_state WHERE review_id = ?", (review_id,)).fetchone()
            self._db.execute(
                "INSERT INTO review_state (review_id, error, error_at) VALUES (?, ?, ?)"
                " ON CONFLICT (review_id) DO UPDATE SET error = excluded.error,"
                " error_at = excluded.error_at",
                (review_id, error, now()),
            )
            changed = old is None or old[0] != error
            if changed:
                self._bump()
        self._notify_if(changed)
        return changed

    def review_states(self) -> dict[str, StoredReview]:
        rows = self._db.execute("SELECT review_id, data, fetched_at, error, error_at FROM review_state")
        return {
            review_id: StoredReview(
                CrState.from_json(json.loads(data)) if data else None, fetched_at, error, error_at
            )
            for review_id, data, fetched_at, error, error_at in rows
        }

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


def _task(data: dict[str, Any]) -> Task:
    data = dict(data)
    data["reviews"] = tuple(data["reviews"])
    data["blocked_by"] = tuple(data["blocked_by"])
    return Task(**data)
