"""Start the tracker: `tracker`.

The tracker keeps its database, log, files, socket, plugins and config.toml in one folder,
TRACKER_HOME or ~/.tracker, that only this user can open. So no other account on the host can
reach it. TCP on 127.0.0.1 is opt-in with --port: any local account can reach that.
"""

from __future__ import annotations

import argparse
import logging
import os
import shlex
import socket
import sys
import tomllib
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aiohttp import web

from .chat import ChatRunner
from .claude import Claude
from .codex import Codex
from .hosts import Hosts, listening
from .markup import set_text_links
from .mcp import Tools
from .model import set_id_links, set_review_ids
from .plugins import load, packages
from .reload import supervise
from .reviews import Reviews
from .sessions import Sessions
from .store import Store
from .sync import Syncer
from .uploads import Uploads
from .web import create_app

HOST = "127.0.0.1"


LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def log_to_file(path: Path) -> None:
    """Keeps every record except the request log, in at most 4 files of 5 MB."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=5 * 1024 * 1024, backupCount=3)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler.addFilter(lambda record: record.name != "aiohttp.access")
    logging.getLogger().addHandler(handler)
    logging.info("log file: %s", path)


def tracker_home() -> Path:
    return Path(os.environ.get("TRACKER_HOME") or Path.home() / ".tracker").expanduser()


def a_path(value: str) -> Path:
    return Path(value).expanduser()


def prepare_socket(path: Path) -> None:
    """Makes the socket folder private, and removes a socket that a stopped server left."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    if not path.is_socket():
        return
    if not listening(path):
        path.unlink()
        return
    raise SystemExit(f"another tracker listens on {path}")


def listen_args(sock: Path, port: int | None) -> dict[str, object]:
    """The listen options for web.run_app. TCP binds 127.0.0.1 and only when a port is given."""
    if port is None:
        return {"path": str(sock)}
    return {"path": str(sock), "host": HOST, "port": port}


def parse_args(argv: list[str], home: Path) -> argparse.Namespace:
    """Each option takes its default from config.toml in the home, then from the command
    line. A key there is an option name without the dashes."""
    parser = argparse.ArgumentParser(prog="tracker", description=__doc__)
    parser.add_argument(
        "--socket",
        type=a_path,
        default=home / "tracker.sock",
        help="Unix socket to listen on; its folder is made private to this user",
    )
    parser.add_argument(
        "--port",
        type=int,
        help="also listen on this TCP port on 127.0.0.1; every local account can reach it",
    )
    parser.add_argument("--db", type=a_path, default=home / "tracker.db")
    parser.add_argument("--interval", type=float, default=300.0, help="seconds between syncs")
    parser.add_argument(
        "--chat-cwd",
        type=a_path,
        default=Path.home(),
        help="folder where chat sessions run; Claude reads files from here",
    )
    parser.add_argument(
        "--claude-command",
        default="claude",
        help="command that starts Claude Code, split like a shell line",
    )
    parser.add_argument(
        "--codex-command",
        default="codex",
        help="command that starts Codex, split like a shell line; chats add app-server",
    )
    parser.add_argument(
        "--log-file",
        type=a_path,
        help="file for warnings and errors; default tracker.log next to the database",
    )
    parser.add_argument(
        "--claude-projects",
        type=a_path,
        default=Path.home() / ".claude" / "projects",
        help="folder that holds the Claude Code session transcripts",
    )
    parser.add_argument(
        "--hosts",
        type=a_path,
        default=home / "hosts",
        help="folder where other hosts forward their tracker socket, as NAME.sock",
    )
    parser.add_argument(
        "--name",
        default=socket.gethostname().split(".")[0],
        help="the name of this host on the page",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="restart the server when the tracker source changes; open pages reload too",
    )
    config = home / "config.toml"
    if config.is_file():
        values = tomllib.loads(config.read_text(encoding="utf-8"))
        known = set(vars(parser.parse_args([])))
        defaults = {key.replace("-", "_"): value for key, value in values.items()}
        if unknown := sorted(set(defaults) - known):
            parser.error(f"{config}: unknown option {', '.join(unknown)}")
        parser.set_defaults(**defaults)
    return parser.parse_args(argv)


def main() -> None:
    home = tracker_home()
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    args = parse_args(sys.argv[1:], home)
    plugin_packages = packages(home / "plugins")
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
    if args.reload:
        supervise(
            [a for a in sys.argv[1:] if a != "--reload"], [p.resolve() for p in plugin_packages]
        )
        return
    log_to_file(args.log_file or args.db.parent / "tracker.log")

    store = Store(args.db)
    registry = load(plugin_packages)
    plugins = registry.projects
    set_text_links(registry.text_links())
    set_id_links(registry.id_links())
    client = Tools(registry.mcp_servers())
    reviews = Reviews(registry.review_sources(client))
    set_review_ids([(source.pattern, source.example) for source in reviews.sources])
    syncer = Syncer(store, plugins, reviews, client, interval=args.interval)
    claude = shlex.split(args.claude_command)
    sessions = Sessions(args.claude_projects, claude)
    run_dir = args.db.parent / "run"
    harnesses = {"claude": Claude(claude), "codex": Codex(shlex.split(args.codex_command))}
    chat = ChatRunner(store, harnesses, args.chat_cwd, run_dir, live_elsewhere=sessions.is_live)
    uploads = Uploads(args.db.parent / "uploads")
    os.umask(0o077)
    hosts = Hosts(args.hosts, args.name)
    app = create_app(store, plugins, syncer, chat, sessions, uploads, hosts)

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
