"""Start the tracker: `tracker --db PATH`.

It listens on a Unix socket in a folder that only this user can open, so no other account on
the host can reach it. TCP on 127.0.0.1 is opt-in with --port: any local account can reach that.
"""

from __future__ import annotations

import argparse
import logging
import os
import shlex
import socket
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aiohttp import web

from .chat import ChatRunner
from .codereview import TOOL as REVIEW_TOOL
from .markup import set_text_links
from .mcp import McpClient
from .model import set_id_links, set_review_ids
from .plugins import load
from .reload import supervise
from .reviews import Reviews
from .sessions import Sessions
from .store import Store
from .sync import Syncer
from .uploads import Uploads
from .web import create_app

HOST = "127.0.0.1"
READ_TOOLS = (REVIEW_TOOL, "GetTicket", "ListTickets")


LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def log_to_file(path: Path) -> None:
    """Keeps every record except the request log, in at most 4 files of 5 MB."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=5 * 1024 * 1024, backupCount=3)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler.addFilter(lambda record: record.name != "aiohttp.access")
    logging.getLogger().addHandler(handler)
    logging.info("log file: %s", path)


def default_socket() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    base = Path(runtime) if runtime else Path.home() / ".local" / "state"
    return base / "tracker" / "tracker.sock"


def prepare_socket(path: Path) -> None:
    """Makes the socket folder private, and removes a socket that a stopped server left."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    if not path.is_socket():
        return
    with socket.socket(socket.AF_UNIX) as probe:
        try:
            probe.connect(str(path))
        except (ConnectionRefusedError, FileNotFoundError):
            path.unlink()
            return
    raise SystemExit(f"another tracker listens on {path}")


def listen_args(sock: Path, port: int | None) -> dict[str, object]:
    """The listen options for web.run_app. TCP binds 127.0.0.1 and only when a port is given."""
    if port is None:
        return {"path": str(sock)}
    return {"path": str(sock), "host": HOST, "port": port}


def default_db() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "tracker" / "tracker.db"


def default_chat_cwd() -> Path:
    return Path.home()


def main() -> None:
    parser = argparse.ArgumentParser(prog="tracker", description=__doc__)
    parser.add_argument(
        "--socket",
        type=Path,
        default=default_socket(),
        help="Unix socket to listen on; its folder is made private to this user",
    )
    parser.add_argument(
        "--port",
        type=int,
        help="also listen on this TCP port on 127.0.0.1; every local account can reach it",
    )
    parser.add_argument("--db", type=Path, default=default_db())
    parser.add_argument("--interval", type=float, default=300.0, help="seconds between syncs")
    parser.add_argument(
        "--mcp-command",
        default="docs-mcp",
        help="command that starts the MCP server, split like a shell line",
    )
    parser.add_argument(
        "--chat-cwd",
        type=Path,
        default=default_chat_cwd(),
        help="folder where chat sessions run; Claude reads files from here",
    )
    parser.add_argument(
        "--claude-command",
        default="claude",
        help="command that starts Claude Code, split like a shell line",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        help="file for warnings and errors; default tracker.log next to the database",
    )
    parser.add_argument(
        "--claude-projects",
        type=Path,
        default=Path.home() / ".claude" / "projects",
        help="folder that holds the Claude Code session transcripts",
    )
    parser.add_argument(
        "--plugins",
        type=Path,
        action="append",
        default=[Path(p) for p in os.environ.get("TRACKER_PLUGINS", "").split(os.pathsep) if p],
        help="a Python package folder with more project plugins; repeat for more."
        " TRACKER_PLUGINS holds a list of them, split by ':'",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="restart the server when the tracker source changes; open pages reload too",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
    if args.reload:
        supervise([a for a in sys.argv[1:] if a != "--reload"], args.plugins)
        return
    log_to_file(args.log_file or args.db.parent / "tracker.log")

    store = Store(args.db)
    registry = load(args.plugins)
    plugins = registry.projects
    set_text_links(registry.text_links())
    set_id_links(registry.id_links())
    client = McpClient(shlex.split(args.mcp_command), READ_TOOLS)
    reviews = Reviews(registry.review_sources(client))
    set_review_ids([(source.pattern, source.example) for source in reviews.sources])
    syncer = Syncer(store, plugins, reviews, client, interval=args.interval)
    claude = shlex.split(args.claude_command)
    sessions = Sessions(args.claude_projects, claude)
    run_dir = args.db.parent / "run"
    chat = ChatRunner(store, claude, args.chat_cwd, run_dir, live_elsewhere=sessions.is_live)
    uploads = Uploads(args.db.parent / "uploads")
    app = create_app(store, plugins, syncer, chat, sessions, uploads)

    async def lifecycle(app: web.Application):
        attached = await chat.attach()
        if attached:
            logging.info("attached to %d running chats", len(attached))
        syncer.start()
        yield
        await chat.close()
        await syncer.stop()
        await client.close()
        store.close()

    app.cleanup_ctx.append(lifecycle)
    logging.info("projects: %s; db: %s", ", ".join(plugins), args.db)
    os.umask(0o077)
    prepare_socket(args.socket)
    if args.port is not None:
        logging.warning(
            "also listening on %s:%d; every local account can reach it", HOST, args.port
        )
    web.run_app(
        app,
        **listen_args(args.socket, args.port),
        shutdown_timeout=5,
        print=lambda line: logging.info("%s", line),
    )


if __name__ == "__main__":
    main()
