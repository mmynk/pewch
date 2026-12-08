"""HTTP API and UI. The server binds to loopback only; the guard below also refuses other sites."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from .model import LINK_KINDS, PRIORITIES, STATUSES, InvalidTask, parse_task
from .plugins import Plugin
from .store import Store
from .sync import Syncer
from .view import task_rows

STATIC = Path(__file__).parent / "static"
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]", "::1"})
HEARTBEAT_S = 25.0
MAX_TASKS_PER_IMPORT = 500

STORE: web.AppKey[Store] = web.AppKey("store", Store)
PLUGINS: web.AppKey[dict[str, Plugin]] = web.AppKey("plugins", dict)
SYNCER: web.AppKey[Syncer] = web.AppKey("syncer", Syncer)
HUB: web.AppKey[Hub] = web.AppKey("hub", object)


class Hub:
    """Fans each new store version out to every open event stream."""

    def __init__(self) -> None:
        self._queues: set[asyncio.Queue[int]] = set()

    def publish(self, version: int) -> None:
        for queue in self._queues:
            queue.put_nowait(version)

    def subscribe(self) -> asyncio.Queue[int]:
        queue: asyncio.Queue[int] = asyncio.Queue()
        self._queues.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[int]) -> None:
        self._queues.discard(queue)


def _hostname(value: str) -> str:
    return (urlsplit(f"//{value}").hostname or "").lower()


@web.middleware
async def local_only(request: web.Request, handler: Any) -> web.StreamResponse:
    """Refuses a Host header that is not loopback, which stops DNS rebinding.

    A write must also come from this origin, or from a client that sends no Origin
    header (curl, a script). A page on another site sends its own Origin, so it cannot write.
    """
    if _hostname(request.host) not in LOCAL_HOSTS:
        raise web.HTTPForbidden(text="host not allowed")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("Origin")
        if origin is not None and (
            urlsplit(origin).scheme != "http"
            or _hostname(urlsplit(origin).netloc) not in LOCAL_HOSTS
        ):
            raise web.HTTPForbidden(text="origin not allowed")
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType(text="send Content-Type: application/json")
    return await handler(request)


async def index(request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


async def get_tasks(request: web.Request) -> web.Response:
    store = request.app[STORE]
    plugins = request.app[PLUGINS]
    return web.json_response(
        {
            "version": store.version,
            "projects": [{"name": p.name, "label": p.label} for p in plugins.values()],
            "tasks": task_rows(store.tasks(), store.review_states()),
            "sync": request.app[SYNCER].status(),
        }
    )


async def post_import(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text="body is not JSON") from None
    if not isinstance(body, dict) or not isinstance(body.get("tasks"), list):
        raise web.HTTPBadRequest(text='body must be {"project": "<name>", "tasks": [...]}')
    project = body.get("project")
    plugins = request.app[PLUGINS]
    if project not in plugins:
        known = ", ".join(sorted(plugins))
        raise web.HTTPBadRequest(text=f"project {project!r} has no plugin. Known: {known}")
    if len(body["tasks"]) > MAX_TASKS_PER_IMPORT:
        raise web.HTTPBadRequest(text=f"at most {MAX_TASKS_PER_IMPORT} tasks per import")

    tasks, errors, seen = [], [], set()
    for index, raw in enumerate(body["tasks"]):
        try:
            task = parse_task(project, raw)
        except InvalidTask as err:
            errors.append({"index": index, "id": _raw_id(raw), "error": str(err)})
            continue
        if task.id in seen:
            errors.append({"index": index, "id": task.id, "error": "id: used twice in this import"})
            continue
        seen.add(task.id)
        tasks.append(task)
    if errors:
        return web.json_response({"imported": 0, "errors": errors}, status=400)

    changed = request.app[STORE].upsert_tasks(tasks)
    if changed:
        request.app[SYNCER].trigger()
    return web.json_response({"imported": len(tasks), "changed": changed})


async def post_refresh(request: web.Request) -> web.Response:
    request.app[SYNCER].trigger()
    return web.json_response({"queued": True}, status=202)


async def get_format(request: web.Request) -> web.Response:
    return web.json_response(
        {
            "endpoint": "POST /api/import with Content-Type: application/json",
            "body": {"project": "<plugin name>", "tasks": ["<task>", "..."]},
            "projects": sorted(request.app[PLUGINS]),
            "rules": [
                "An import adds or updates rows by (project, id). It removes nothing.",
                "Set status to done to hide a row.",
                "One bad row rejects the whole import. The reply lists each error.",
            ],
            "task": {
                "id": "required. Lowercase letters, digits, '.', '_', '-'. Stable across imports.",
                "name": "required. Short task name.",
                "description": "one or two sentences.",
                "status": f"one of {', '.join(STATUSES)}. Default todo.",
                "priority": f"one of {', '.join(PRIORITIES)}. Default normal.",
                "reviews": "list of review ids, e.g. PR-1. The tracker reads their review state.",
                "next_action": "the next step, e.g. 'Merge the pull request'.",
                "owner": "who takes the next step, e.g. Alex, session demo-1, reviewer.",
                "decision": "the exact question Alex must answer. Empty when none.",
                "blocked_by": "list of task ids, review ids or free text.",
                "parent": "id of the parent task in the same project.",
                "links": f"object with keys {', '.join(LINK_KINDS)}. explainer: a path inside the "
                "project docs folder or an https URL. ticket: a task id or URL. slack: https URL.",
            },
        }
    )


async def get_events(request: web.Request) -> web.StreamResponse:
    hub = request.app[HUB]
    response = web.StreamResponse(
        headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"}
    )
    await response.prepare(request)
    queue = hub.subscribe()
    try:
        await response.write(f"event: version\ndata: {request.app[STORE].version}\n\n".encode())
        while True:
            try:
                version = await asyncio.wait_for(queue.get(), HEARTBEAT_S)
            except TimeoutError:
                await response.write(b": heartbeat\n\n")
                continue
            await response.write(f"event: version\ndata: {version}\n\n".encode())
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        hub.unsubscribe(queue)
    return response


async def get_doc(request: web.Request) -> web.FileResponse:
    plugin = request.app[PLUGINS].get(request.match_info["project"])
    if plugin is None or plugin.docs_root is None:
        raise web.HTTPNotFound(text="this project has no docs folder")
    root = plugin.docs_root.resolve()
    path = (root / request.match_info["path"]).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise web.HTTPNotFound(text="no such explainer")
    headers = {"Content-Security-Policy": "sandbox allow-scripts allow-popups"}
    if path.suffix.lower() in (".md", ".markdown", ".txt"):
        headers["Content-Type"] = "text/plain; charset=utf-8"
    return web.FileResponse(path, headers=headers)


def _raw_id(raw: Any) -> Any:
    return raw.get("id") if isinstance(raw, dict) else None


def create_app(store: Store, plugins: dict[str, Plugin], syncer: Syncer) -> web.Application:
    app = web.Application(middlewares=[local_only])
    hub = Hub()
    store.on_change(hub.publish)
    app[STORE] = store
    app[PLUGINS] = plugins
    app[SYNCER] = syncer
    app[HUB] = hub
    app.router.add_get("/", index)
    app.router.add_static("/static/", STATIC)
    app.router.add_get("/api/tasks", get_tasks)
    app.router.add_get("/api/format", get_format)
    app.router.add_get("/api/events", get_events)
    app.router.add_post("/api/import", post_import)
    app.router.add_post("/api/refresh", post_refresh)
    app.router.add_get("/docs/{project}/{path:.+}", get_doc)
    return app
