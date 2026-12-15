"""Periodic sync: plugin rows, then the state of every review on an open task."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from ..mcp import McpError
from ..model import InvalidTask, parse_task
from ..plugins import Context, Plugin
from ..reviews import ReviewError, Reviews
from ..store import Store, now

log = logging.getLogger(__name__)


class Syncer:
    def __init__(
        self,
        store: Store,
        plugins: dict[str, Plugin],
        reviews: Reviews,
        ctx: Context,
        interval: float = 300.0,
        concurrency: int = 4,
    ):
        self._store = store
        self._plugins = plugins
        self.reviews = reviews
        self._ctx = ctx
        self._interval = interval
        self._limit = asyncio.Semaphore(concurrency)
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.running = False
        self.last_error: str | None = None

    def start(self) -> None:
        self._task = asyncio.ensure_future(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def trigger(self) -> None:
        self._wake.set()

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "last_sync": self._store.get_meta("last_sync"),
            "interval_s": self._interval,
            "error": self.last_error,
        }

    async def _loop(self) -> None:
        while True:
            try:
                await self.run_once()
            except Exception as err:
                log.exception("sync failed")
                self.last_error = f"sync failed: {err}"
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self._interval)
            self._wake.clear()

    async def run_once(self) -> None:
        self.running = True
        errors: list[str] = []
        try:
            for plugin in self._plugins.values():
                error = await self._collect(plugin)
                if error:
                    errors.append(error)
            await asyncio.gather(*(self._sync_review(review_id) for review_id in self._reviews_to_sync()))
        finally:
            self.running = False
            self.last_error = "; ".join(errors) or None
            self._store.set_meta("last_sync", now())

    async def _collect(self, plugin: Plugin) -> str | None:
        try:
            rows = await plugin.collect(self._ctx)
            tasks = [parse_task(plugin.name, row) for row in rows]
        except (InvalidTask, McpError) as err:
            return f"{plugin.name}: {err}"
        self._store.upsert_tasks(tasks)
        return None

    def _reviews_to_sync(self) -> list[str]:
        states = self._store.review_states()
        reviews: dict[str, None] = {}
        for stored in self._store.tasks():
            done = stored.task.status == "done"
            for review_id in stored.task.reviews:
                if self.reviews.source(review_id) is None:
                    continue
                known = states.get(review_id)
                if done:
                    # A done task needs one readable state, for its drift note.
                    if known and (known.state or known.error):
                        continue
                elif known and known.state and known.state.final and not known.error:
                    continue
                reviews[review_id] = None
        return list(reviews)

    async def _sync_review(self, review_id: str) -> None:
        async with self._limit:
            try:
                state = await self.reviews.fetch(review_id)
            except ReviewError as err:
                self._store.set_review_error(review_id, str(err))
                return
            self._store.set_review_state(state)
