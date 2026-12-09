"""Start the tracker: `tracker --db PATH`. It listens on 127.0.0.1 only."""

from __future__ import annotations

import argparse
import logging
import os
import shlex
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aiohttp import web

from .chat import ChatRunner
from .codereview import TOOL as REVIEW_TOOL
from .codereview import fetch_review_state
from .mcp import McpClient
from .plugins import discover
from .reload import supervise
from .sessions import Sessions
from .store import Store
from .sync import Syncer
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


def default_db() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "tracker" / "tracker.db"


def default_chat_cwd() -> Path:
    return Path.home()


def main() -> None:
    parser = argparse.ArgumentParser(prog="tracker", description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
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
        default=os.environ.get("TRACKER_CLAUDE_COMMAND", "claude"),
        help="command that starts Claude Code, split like a shell line; default "
        "$TRACKER_CLAUDE_COMMAND or claude",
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
        "--reload",
        action="store_true",
        help="restart the server when the tracker source changes; open pages reload too",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
    if args.reload:
        supervise([a for a in sys.argv[1:] if a != "--reload"])
        return
    log_to_file(args.log_file or args.db.parent / "tracker.log")

    store = Store(args.db)
    plugins = discover()
    client = McpClient(shlex.split(args.mcp_command), READ_TOOLS)

    async def fetch(review_id: str):
        return await fetch_review_state(client, review_id)

    syncer = Syncer(store, plugins, fetch, client, interval=args.interval)
    claude = shlex.split(args.claude_command)
    sessions = Sessions(args.claude_projects, claude)
    chat = ChatRunner(store, claude, args.chat_cwd, live_elsewhere=sessions.is_live)
    app = create_app(store, plugins, syncer, chat, sessions)

    async def lifecycle(app: web.Application):
        syncer.start()
        yield
        await chat.close()
        await syncer.stop()
        await client.close()
        store.close()

    app.cleanup_ctx.append(lifecycle)
    logging.info("projects: %s; db: %s", ", ".join(plugins), args.db)
    web.run_app(
        app,
        host=HOST,
        port=args.port,
        shutdown_timeout=5,
        print=lambda line: logging.info("%s", line),
    )


if __name__ == "__main__":
    main()
