"""HTTP API and UI. The server binds to loopback only; the guard below also refuses other sites."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import os
import uuid
from collections.abc import Sequence
from ipaddress import ip_address, ip_network
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, urlsplit

from aiohttp import web

from ..agents.sessions import LiveListError, Sessions, history, title
from ..chat.message_parts import user_parts
from ..chat.runner import LIVE_ELSEWHERE, SAFE_NAME, ChatError, ChatRunner
from ..chat.uploads import MAX_BYTES, UploadError, Uploads, with_files
from ..hosts.hub import Hosts
from ..markup import safe_html
from ..model import LINK_KINDS, PRIORITIES, STATUSES, InvalidTask, link_kinds, parse_task
from ..plugins import Plugin
from ..reviews import Reviews
from ..store import Store
from ..system.tailscale import Owner
from ..tasks.sync import Syncer
from ..tasks.view import task_rows
from .docs import MARKDOWN, Doc, DocIndex, is_public, render_markdown

STATIC = Path(__file__).parent / "static"
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]", "::1"})
TAILNET = ".ts.net"
TAILNET_SOURCES = (ip_network("100.64.0.0/10"), ip_network("fd7a:115c:a1e0::/48"))
HEARTBEAT_S = 25.0
MAX_WORKSPACES = 10
PAGE = 150
"""Chat messages per request. A long chat loads older pages as the reader scrolls up."""
MAX_TASKS_PER_IMPORT = 500
PAGE_CSP = (
    "default-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)
"""Chat answers are inserted as HTML, so the page must not run a script that the HTML carries."""
BOOT_ID = uuid.uuid4().hex
"""Changes on each server start. A page that sees a new value reloads, so it runs the new code."""

STORE: web.AppKey[Store] = web.AppKey("store", Store)
PLUGINS: web.AppKey[dict[str, Plugin]] = web.AppKey("plugins", dict)
SYNCER: web.AppKey[Syncer] = web.AppKey("syncer", Syncer)
HUB: web.AppKey[Hub] = web.AppKey("hub", object)
DOCS: web.AppKey[dict[str, DocIndex]] = web.AppKey("docs", dict)
CHAT: web.AppKey[ChatRunner] = web.AppKey("chat", ChatRunner)
SESSIONS: web.AppKey[Sessions] = web.AppKey("sessions", Sessions)
UPLOADS: web.AppKey[Uploads] = web.AppKey("uploads", Uploads)
HOSTS: web.AppKey[Hosts] = web.AppKey("hosts", Hosts)
ORIGINS: web.AppKey[frozenset[str]] = web.AppKey("origins", frozenset)
TAILSCALE_USERS: web.AppKey[frozenset[str]] = web.AppKey("tailscale_users", frozenset)
TAILSCALE_OWNER: web.AppKey[Owner] = web.AppKey("tailscale_owner", Owner)
MAX_BODY = MAX_BYTES * 4 // 3 + 64 * 1024
"""A file comes as base64 in JSON, which is a third larger than the file."""


class Hub:
    """Fans each event out to every open event stream."""

    def __init__(self) -> None:
        self._queues: set[asyncio.Queue[tuple[str, str] | None]] = set()

    def publish(self, version: int) -> None:
        self.send("version", str(version))

    def send(self, event: str, data: str) -> None:
        """Data must be one line."""
        for queue in self._queues:
            queue.put_nowait((event, data))

    def close(self) -> None:
        """Ends every stream, so a shutdown does not wait for idle clients."""
        for queue in self._queues:
            queue.put_nowait(None)

    def subscribe(self) -> asyncio.Queue[tuple[str, str] | None]:
        queue: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue()
        self._queues.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[tuple[str, str] | None]) -> None:
        self._queues.discard(queue)


def _hostname(value: str) -> str:
    return (urlsplit(f"//{value}").hostname or "").lower()


log = logging.getLogger(__name__)


@web.middleware
async def plain_errors(request: web.Request, handler: Any) -> web.StreamResponse:
    """A fault in a handler answers 500 with the exception in one line, so the page can show
    the cause. The trace goes to the log."""
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except Exception as err:
        log.exception("%s %s failed", request.method, request.path)
        raise web.HTTPInternalServerError(
            text=f"pewch failed: {type(err).__name__}: {err}. The trace is in pewch.log."
        ) from err


def _tailnet_page(request: web.Request) -> str:
    """The tailnet address that the browser opened, or "" for a request from elsewhere.
    `tailscale serve` keeps that address in Host for a port, and only in X-Forwarded-Host for
    a Unix socket."""
    for value in (request.host, request.headers.get("X-Forwarded-Host", "")):
        if _hostname(value).endswith(TAILNET):
            return value.lower()
    return ""


def _sent_by_tailscale(request: web.Request) -> bool:
    """`tailscale serve` picks the site by the TLS server name, so the caller can send any Host,
    loopback too. The caller cannot remove or change the two headers read here."""
    if "Tailscale-Funnel-Request" in request.headers:
        return True
    try:
        source = ip_address(request.headers.get("X-Forwarded-For", ""))
    except ValueError:
        return False
    return any(source in network for network in TAILNET_SOURCES)


@web.middleware
async def local_only(request: web.Request, handler: Any) -> web.StreamResponse:
    """Refuses a Host header that is neither loopback nor a tailnet name, which stops DNS
    rebinding. A request for a tailnet name, or one that Tailscale passed on, must also carry
    an allowed login. `tailscale serve` sets that header itself and drops one that the caller
    sent.

    A write must also come from this origin, from an origin named with --origin, or from a
    client that sends no Origin header (curl, a script). A page on another site sends its own
    Origin, so it cannot write.
    """
    page = _tailnet_page(request)
    host = _hostname(request.host)
    if host not in LOCAL_HOSTS and not host.endswith(TAILNET):
        raise web.HTTPForbidden(text="host not allowed")
    if page or _sent_by_tailscale(request):
        login = request.headers.get("Tailscale-User-Login", "").lower()
        if not login or (
            login not in request.app[TAILSCALE_USERS]
            and login != await request.app[TAILSCALE_OWNER]()
        ):
            raise web.HTTPForbidden(
                text="only the Tailscale login that owns this machine may use pewch;"
                " allow another one with --tailscale-user"
            )
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("Origin")
        if (
            origin is not None
            and origin not in request.app[ORIGINS]
            and not (page and origin == f"https://{page}")
            and (
                urlsplit(origin).scheme != "http"
                or _hostname(urlsplit(origin).netloc) not in LOCAL_HOSTS
            )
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
            "tasks": task_rows(store.tasks(), store.review_states(), request.app[SYNCER].reviews),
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
                "reviews": _reviews_note(request.app[SYNCER].reviews),
                "next_action": "the next step, e.g. 'Merge the pull request'.",
                "owner": "who takes the next step, e.g. Alex, session demo-1, reviewer.",
                "decision": "the exact question Alex must answer. Empty when none.",
                "blocked_by": "list of task ids, review ids or free text.",
                "parent": "id of the parent task in the same project.",
                "links": f"object with keys {', '.join(link_kinds())}. explainer: a path inside"
                " the project docs folder or an https URL. Any other kind: an https URL"
                f"{_id_kinds_note()}.",
            },
        }
    )


def _reviews_note(reviews: Reviews) -> str:
    if not reviews.sources:
        return "list of code review ids. No review source is loaded, so pewch reads none."
    sources = ", ".join(f"{s.name} ({s.example})" for s in reviews.sources)
    return f"list of code review ids. Pewch reads their state from {sources}."


def _id_kinds_note() -> str:
    kinds = [k for k in link_kinds() if k not in LINK_KINDS]
    return f", or for {', '.join(kinds)} an id" if kinds else ""


async def get_events(request: web.Request) -> web.StreamResponse:
    hub = request.app[HUB]
    response = web.StreamResponse(
        headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"}
    )
    await response.prepare(request)
    queue = hub.subscribe()
    try:
        await response.write(f"event: boot\ndata: {BOOT_ID}\n\n".encode())
        await response.write(f"event: version\ndata: {request.app[STORE].version}\n\n".encode())
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), HEARTBEAT_S)
            except TimeoutError:
                await response.write(b"event: ping\ndata: 1\n\n")
                continue
            if item is None:
                break
            event, data = item
            await response.write(f"event: {event}\ndata: {data}\n\n".encode())
    except ConnectionResetError, asyncio.CancelledError:
        pass
    finally:
        hub.unsubscribe(queue)
    return response


async def list_hosts(request: web.Request) -> web.Response:
    hosts = request.app[HOSTS]
    return web.json_response({"name": hosts.name, "hosts": hosts.names()})


async def to_host(request: web.Request) -> web.StreamResponse:
    return await request.app[HOSTS].forward(request, request.match_info["host"])


async def docs_page(request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC / "docs.html", headers={"Cache-Control": "no-cache"})


async def docs_slash(request: web.Request) -> web.StreamResponse:
    raise web.HTTPFound("/docs")


def _indexes(request: web.Request) -> dict[str, DocIndex]:
    indexes = request.app[DOCS]
    project = request.query.get("project")
    if project is None:
        return indexes
    if project not in indexes:
        raise web.HTTPNotFound(text="this project has no docs folder")
    return {project: indexes[project]}


def _doc_view(project: str, doc: Doc) -> dict[str, Any]:
    return {
        "project": project,
        "path": doc.path,
        "title": doc.title,
        "mtime": doc.mtime,
        "size": doc.size,
        "url": f"/docs/{project}/{quote(doc.path)}",
    }


async def get_docs(request: web.Request) -> web.Response:
    indexes = _indexes(request)
    docs = await asyncio.to_thread(
        lambda: [_doc_view(name, doc) for name, index in indexes.items() for doc in index.docs()]
    )
    labels = {name: request.app[PLUGINS][name].label for name in request.app[DOCS]}
    return web.json_response({"projects": labels, "docs": docs})


async def search_docs(request: web.Request) -> web.Response:
    query = request.query.get("q", "")[:200]
    indexes = _indexes(request)

    def run() -> list[dict[str, Any]]:
        results = []
        for name, index in indexes.items():
            for doc, snippet in index.search(query):
                results.append({**_doc_view(name, doc), "snippet": snippet})
        return results[:50]

    return web.json_response({"query": query, "results": await asyncio.to_thread(run)})


async def get_doc(request: web.Request) -> web.StreamResponse:
    index = request.app[DOCS].get(request.match_info["project"])
    if index is None:
        raise web.HTTPNotFound(text="this project has no docs folder")
    root = index.root.resolve()
    path = (root / request.match_info["path"]).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise web.HTTPNotFound(text="no such doc")
    rel = PurePosixPath(path.relative_to(root).as_posix())
    if not is_public(rel):
        raise web.HTTPNotFound(text="no such doc")
    suffix = rel.suffix.lower()
    if suffix in MARKDOWN and "raw" not in request.query:
        source = await asyncio.to_thread(path.read_text, encoding="utf-8", errors="replace")
        return web.Response(
            text=render_markdown(source, str(rel)),
            content_type="text/html",
            headers={"Content-Security-Policy": "sandbox allow-popups"},
        )
    headers = {"Content-Security-Policy": "sandbox allow-scripts allow-popups"}
    if suffix in MARKDOWN or suffix == ".txt":
        headers["Content-Type"] = "text/plain; charset=utf-8"
    return web.FileResponse(path, headers=headers)


async def chat_page(request: web.Request) -> web.FileResponse:
    return web.FileResponse(
        STATIC / "chat.html",
        headers={"Cache-Control": "no-cache", "Content-Security-Policy": PAGE_CSP},
    )


def _chat_view(request: web.Request, chat: dict[str, Any]) -> dict[str, Any]:
    runner = request.app[CHAT]
    return {
        **chat,
        "cwd": chat["cwd"] or str(runner.cwd),
        "agent": runner.label(chat["harness"]),
        "empty": not request.app[STORE].has_messages(chat["id"]),
        "running": runner.running(chat["id"]),
        "queued": [{**q, "parts": user_parts(q["text"])} for q in runner.queued(chat["id"])],
        "tasks": runner.tasks(chat["id"]),
    }


async def list_chats(request: web.Request) -> web.Response:
    chats = [_chat_view(request, c) for c in request.app[STORE].chats()]
    default = str(request.app[CHAT].cwd)
    workspaces = list(dict.fromkeys([*(c["cwd"] for c in chats), default]))[:MAX_WORKSPACES]
    agents = request.app[CHAT].agents()
    return web.json_response(
        {
            "cwd": default,
            "chats": chats,
            "workspaces": workspaces,
            "agents": agents,
            "drops_repeats": True,
        }
    )


async def search_chats(request: web.Request) -> web.Response:
    results = [
        {**chat, "agent": request.app[CHAT].label(chat["harness"])}
        for chat in request.app[STORE].search_chats(request.query.get("q", "")[:200])
    ]
    return web.json_response({"results": results})


async def _json_object(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json() if request.can_read_body else {}
    except ValueError:
        raise web.HTTPBadRequest(text="body is not JSON") from None
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="body must be a JSON object")
    return body


def _workspace(value: Any) -> str:
    """A folder for Claude to work in: an absolute path, or one that starts with ~."""
    if not isinstance(value, str) or not value.strip():
        raise web.HTTPBadRequest(text="cwd must be a folder path")
    path = Path(value.strip()).expanduser()
    if not path.is_absolute():
        raise web.HTTPBadRequest(text=f"{value}: give an absolute path")
    if not path.is_dir():
        raise web.HTTPBadRequest(text=f"{value}: no such folder")
    return str(path)


MAX_FOLDERS = 50


def subfolders(typed: str) -> list[str]:
    """The folders that complete the typed path, as the user typed it plus the name and a "/".
    A name that starts with a dot shows only when the typed name does."""
    if not typed.startswith(("/", "~/")):
        return []
    head, _, stem = typed.rpartition("/")
    parent = Path(head + "/").expanduser()
    try:
        entries = list(os.scandir(parent))
    except OSError:
        return []
    names = []
    for entry in entries:
        if not entry.name.startswith(stem) or entry.name.startswith(".") != stem.startswith("."):
            continue
        with contextlib.suppress(OSError):
            if entry.is_dir():
                names.append(entry.name)
    return [f"{head}/{name}/" for name in sorted(names)[:MAX_FOLDERS]]


async def list_folders(request: web.Request) -> web.Response:
    typed = request.query.get("prefix", "")
    return web.json_response({"folders": await asyncio.to_thread(subfolders, typed)})


async def create_chat(request: web.Request) -> web.Response:
    body = await _json_object(request)
    cwd = _workspace(body["cwd"]) if body.get("cwd") is not None else None
    harness = body.get("harness", "claude")
    if harness not in {agent["name"] for agent in request.app[CHAT].agents()}:
        raise web.HTTPBadRequest(text=f"{harness}: no such agent on this host")
    chat_id = str(uuid.uuid4())
    request.app[STORE].create_chat(chat_id, cwd=cwd, harness=harness)
    return web.json_response({"id": chat_id}, status=201)


async def set_chat_cwd(request: web.Request) -> web.Response:
    chat = _chat_or_404(request)
    cwd = _workspace((await _json_object(request)).get("cwd"))
    if not request.app[STORE].set_chat_cwd(chat["id"], cwd):
        raise web.HTTPConflict(text="a started session stays in the folder where it began")
    return web.json_response({"cwd": cwd})


async def mark_chat_read(request: web.Request) -> web.Response:
    """The reader saw the chat up to the message with this id."""
    chat = _chat_or_404(request)
    message_id = (await _json_object(request)).get("id")
    if not isinstance(message_id, int) or isinstance(message_id, bool) or message_id < 0:
        raise web.HTTPBadRequest(text="id must be a message id")
    request.app[STORE].mark_read(chat["id"], message_id)
    return web.json_response({"read": message_id})


async def archive_chat(request: web.Request) -> web.Response:
    """Puts the chat in the archive, or takes it out with {"archived": false}."""
    chat = _chat_or_404(request)
    archived = (await _json_object(request)).get("archived", True)
    if not isinstance(archived, bool):
        raise web.HTTPBadRequest(text="archived must be true or false")
    request.app[STORE].archive_chat(chat["id"], archived)
    return web.json_response({"archived": archived})


async def delete_chat(request: web.Request) -> web.Response:
    """Removes the chat, its messages and its attached files. Claude's own session file stays."""
    chat = _chat_or_404(request)
    await request.app[CHAT].end(chat["id"])
    request.app[STORE].delete_chat(chat["id"])
    request.app[UPLOADS].remove(chat["id"])
    return web.json_response({"deleted": chat["id"]})


def _chat_or_404(request: web.Request) -> dict[str, Any]:
    chat = request.app[STORE].chat(request.match_info["chat_id"])
    if chat is None:
        raise web.HTTPNotFound(text="no such chat")
    return chat


def _message_id(request: web.Request, name: str) -> int | None:
    value = request.query.get(name)
    if value is None:
        return None
    if not value.isdigit():
        raise web.HTTPBadRequest(text=f"{name} must be a message id")
    return int(value)


async def get_chat(request: web.Request) -> web.Response:
    """The newest PAGE messages, or the page older than ?before=<id>. With ?after=<id>, only
    the newer messages; when more than PAGE are newer, the newest page with "reset" instead."""
    chat = _chat_or_404(request)
    store = request.app[STORE]
    before, after = _message_id(request, "before"), _message_id(request, "after")
    page: dict[str, Any] = {}
    if after is not None:
        messages = store.chat_messages(chat["id"], after=after, limit=PAGE + 1)
        if len(messages) > PAGE:
            messages, page["reset"] = messages[1:], True
    else:
        messages = store.chat_messages(chat["id"], before=before, limit=PAGE)
    if after is None or page:
        page["more"] = bool(messages) and store.has_older_messages(chat["id"], messages[0]["id"])
    for message in messages:
        if message["role"] == "assistant":
            message["html"] = safe_html(message["text"])
        elif message["role"] == "user":
            message["parts"] = user_parts(message["text"])
    return web.json_response(
        {
            "chat": _chat_view(request, chat),
            "messages": messages,
            "draft": request.app[CHAT].draft(chat["id"]),
            **page,
        }
    )


async def post_chat_message(request: web.Request) -> web.Response:
    chat = _chat_or_404(request)
    try:
        body = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text="body is not JSON") from None
    text = body.get("text") if isinstance(body, dict) else None
    files = body.get("files", []) if isinstance(body, dict) else None
    if not isinstance(text, str) or not isinstance(files, list):
        raise web.HTTPBadRequest(text='body must be {"text": "...", "files": ["<path>"]}')
    send_id = body.get("id")
    if send_id is not None and not (isinstance(send_id, str) and SAFE_NAME.fullmatch(send_id)):
        raise web.HTTPBadRequest(text="id must be 1 to 64 letters, digits or dashes")
    uploads = request.app[UPLOADS]
    if not all(isinstance(f, str) and uploads.owns(chat["id"], f) for f in files):
        raise web.HTTPBadRequest(text="a file is not attached to this chat")
    text = with_files(text, files)
    try:
        await request.app[CHAT].send(chat["id"], text, send_id)
    except ChatError as err:
        raise web.HTTPConflict(text=str(err)) from None
    return web.json_response({"queued": True}, status=202)


async def post_chat_file(request: web.Request) -> web.Response:
    chat = _chat_or_404(request)
    try:
        body = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text="body is not JSON") from None
    name = body.get("name") if isinstance(body, dict) else None
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(name, str) or not isinstance(data, str):
        raise web.HTTPBadRequest(text='body must be {"name": "...", "data": "<base64>"}')
    try:
        raw = base64.b64decode(data, validate=True)
        path = request.app[UPLOADS].save(chat["id"], name, raw)
    except (binascii.Error, UploadError) as err:
        raise web.HTTPBadRequest(text=str(err)) from None
    return web.json_response({"path": str(path), "name": path.name, "size": len(raw)}, status=201)


async def cancel_queued(request: web.Request) -> web.Response:
    chat = _chat_or_404(request)
    try:
        body = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text="body is not JSON") from None
    queue_id = body.get("id") if isinstance(body, dict) else None
    if queue_id is not None and not isinstance(queue_id, str):
        raise web.HTTPBadRequest(text='body must be {} or {"id": "..."}')
    texts = request.app[CHAT].cancel_queued(chat["id"], queue_id)
    if queue_id is not None and not texts:
        raise web.HTTPConflict(text="the agent already has this message")
    return web.json_response({"texts": texts})


async def stop_chat(request: web.Request) -> web.Response:
    """With {"undo": true}, a turn that shows nothing yet also takes back its message, and
    the reply holds the message text in "restored"."""
    chat = _chat_or_404(request)
    body = await request.json() if request.can_read_body else {}
    if not isinstance(body, dict) or not isinstance(body.get("undo", False), bool):
        raise web.HTTPBadRequest(text='body must be {} or {"undo": true}')
    restored = await request.app[CHAT].stop(chat["id"], undo=body.get("undo", False))
    return web.json_response({"stopping": True, "restored": restored})


async def list_sessions(request: web.Request) -> web.Response:
    sessions, error = await request.app[SESSIONS].list()
    hosted = {c["id"] for c in request.app[STORE].chats()}
    runner = request.app[CHAT]
    rows = [
        {**s.to_json(), "live": s.live and not runner.owns(s.id), "hosted": s.id in hosted}
        for s in sessions
    ]
    return web.json_response({"sessions": rows, "error": error})


async def _session_or_404(request: web.Request) -> tuple[str, Path, str, str]:
    session_id = request.match_info["session_id"]
    found = await request.app[SESSIONS].summary(session_id)
    if found is None:
        raise web.HTTPNotFound(text="no transcript for this session")
    path, summary = found
    return session_id, path, summary.cwd, title(summary.titles, session_id)


async def continue_session(request: web.Request) -> web.Response:
    session_id, path, cwd, name = await _session_or_404(request)
    store, runner = request.app[STORE], request.app[CHAT]
    if not runner.owns(session_id):
        try:
            if await request.app[SESSIONS].is_live(session_id):
                raise web.HTTPConflict(text=LIVE_ELSEWHERE)
        except LiveListError as err:
            raise web.HTTPServiceUnavailable(text=str(err)) from None
        messages = await asyncio.to_thread(history, path)
        if store.chat(session_id) is None:
            store.create_chat(session_id, title=name, cwd=cwd, session_started=True)
        store.replace_chat_messages(session_id, messages)
    return web.json_response({"id": session_id})


async def branch_session(request: web.Request) -> web.Response:
    session_id, path, cwd, name = await _session_or_404(request)
    store = request.app[STORE]
    chat_id = str(uuid.uuid4())
    messages = await asyncio.to_thread(history, path)
    store.create_chat(chat_id, title=f"Branch: {name}"[:80], cwd=cwd, fork_from=session_id)
    store.replace_chat_messages(chat_id, messages)
    return web.json_response({"id": chat_id}, status=201)


def _raw_id(raw: Any) -> Any:
    return raw.get("id") if isinstance(raw, dict) else None


async def no_cache_static(request: web.Request, response: web.StreamResponse) -> None:
    if request.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"


async def _close_streams(app: web.Application) -> None:
    app[HUB].close()
    app[HOSTS].close()


async def _watch_hosts(app: web.Application):
    watch = asyncio.create_task(app[HOSTS].watch())
    yield
    watch.cancel()


def create_app(
    store: Store,
    plugins: dict[str, Plugin],
    syncer: Syncer,
    chat: ChatRunner,
    sessions: Sessions,
    uploads: Uploads,
    hosts: Hosts | None = None,
    origins: Sequence[str] = (),
    fonts: Path | None = None,
    tailscale_users: Sequence[str] = (),
    tailscale_owner: Owner | None = None,
) -> web.Application:
    """`fonts` is the folder that the server downloads the page fonts into. Without the
    files, the page uses system fonts."""
    app = web.Application(middlewares=[local_only, plain_errors], client_max_size=MAX_BODY)
    app[ORIGINS] = frozenset(origins)
    app[TAILSCALE_USERS] = frozenset(tailscale_users)
    app[TAILSCALE_OWNER] = tailscale_owner or Owner()
    app.on_response_prepare.append(no_cache_static)
    hub = Hub()
    store.on_change(hub.publish)
    chat.on_live(lambda chat_id: hub.send("live", json.dumps({"chat": chat_id})))
    chat.on_draft(
        lambda chat_id, text: hub.send("draft", json.dumps({"chat": chat_id, "text": text}))
    )
    app[STORE] = store
    app[PLUGINS] = plugins
    app[SYNCER] = syncer
    app[HUB] = hub
    app[CHAT] = chat
    app[SESSIONS] = sessions
    app[UPLOADS] = uploads
    app[HOSTS] = hosts = hosts or Hosts(None, "local")
    hosts.on_change(lambda names: hub.send("hosts", json.dumps(names)))
    app.on_shutdown.append(_close_streams)
    app.cleanup_ctx.append(_watch_hosts)
    app[DOCS] = {name: DocIndex(p.docs_root) for name, p in plugins.items() if p.docs_root}
    app.router.add_get("/", index)
    if fonts is not None:
        fonts.mkdir(parents=True, exist_ok=True)
        app.router.add_static("/static/fonts/", fonts)
    app.router.add_static("/static/", STATIC)
    app.router.add_get("/api/tasks", get_tasks)
    app.router.add_get("/api/format", get_format)
    app.router.add_get("/api/events", get_events)
    app.router.add_post("/api/import", post_import)
    app.router.add_post("/api/refresh", post_refresh)
    app.router.add_get("/chat", chat_page)
    app.router.add_get("/api/chats", list_chats)
    app.router.add_get("/api/search", search_chats)
    app.router.add_get("/api/folders", list_folders)
    app.router.add_post("/api/chats", create_chat)
    app.router.add_get("/api/chats/{chat_id}", get_chat)
    app.router.add_post("/api/chats/{chat_id}/messages", post_chat_message)
    app.router.add_post("/api/chats/{chat_id}/files", post_chat_file)
    app.router.add_post("/api/chats/{chat_id}/stop", stop_chat)
    app.router.add_post("/api/chats/{chat_id}/cwd", set_chat_cwd)
    app.router.add_post("/api/chats/{chat_id}/delete", delete_chat)
    app.router.add_post("/api/chats/{chat_id}/read", mark_chat_read)
    app.router.add_post("/api/chats/{chat_id}/archive", archive_chat)
    app.router.add_post("/api/chats/{chat_id}/queue/cancel", cancel_queued)
    app.router.add_get("/api/sessions", list_sessions)
    app.router.add_post("/api/sessions/{session_id}/continue", continue_session)
    app.router.add_post("/api/sessions/{session_id}/branch", branch_session)
    app.router.add_get("/api/hosts", list_hosts)
    app.router.add_route("*", "/h/{host}/api/{path:.*}", to_host)
    app.router.add_get("/docs", docs_page)
    app.router.add_get("/docs/", docs_slash)
    app.router.add_get("/api/docs", get_docs)
    app.router.add_get("/api/docs/search", search_docs)
    app.router.add_get("/docs/{project}/{path:.+}", get_doc)
    return app
