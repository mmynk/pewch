"""Start the pewch server: `pewch`.

Pewch keeps its database, log, files, socket, plugins and config.toml in one folder,
PEWCH_HOME or ~/.pewch, that only this user can open. So no other account on the host can
reach it. TCP on 127.0.0.1 is opt-in with --port: any local account can reach that.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import shlex
import sys
import tomllib
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aiohttp import web
from aiohttp.log import access_logger

from .agents.claude import Claude
from .agents.codex import Codex
from .agents.sessions import Sessions
from .chat.runner import ChatRunner
from .chat.uploads import Uploads
from .hosts.connections import Connections
from .hosts.hub import Hosts, listening
from .hosts.remote import add, installed_from, list_hosts, remove
from .markup import set_text_links
from .mcp import Tools
from .model import set_id_links, set_review_ids
from .plugins import load, packages
from .reviews import Reviews
from .store import Store
from .system import launchd, systemd
from .system.process import MAC
from .system.reload import supervise
from .tasks.sync import Syncer
from .web import fonts
from .web.app import create_app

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


def pewch_home() -> Path:
    return Path(os.environ.get("PEWCH_HOME") or Path.home() / ".pewch").expanduser()


def a_path(value: str) -> Path:
    return Path(value).expanduser()


ORIGIN = re.compile(r"^https://[a-z0-9.-]+(:[0-9]+)?$")


def an_origin(value: str) -> str:
    """An https origin with no path. A page there may send writes, so it must be exact."""
    origin = value.strip().rstrip("/").lower()
    if not ORIGIN.fullmatch(origin):
        raise argparse.ArgumentTypeError(f"{value}: give an origin such as https://name.example")
    return origin


def a_login(value: str) -> str:
    """A config file can give a string in place of a list, which arrives here one character at a
    time."""
    login = value.strip().lower()
    if "@" not in login:
        raise argparse.ArgumentTypeError("give a Tailscale login, such as me@example.com")
    return login


def prepare_socket(path: Path) -> None:
    """Makes the socket folder private, and removes a socket that a stopped server left."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    if not path.is_socket():
        return
    if not listening(path):
        path.unlink()
        return
    raise SystemExit(f"another pewch server listens on {path}")


def listen_args(sock: Path, port: int | None) -> dict[str, object]:
    """The listen options for web.run_app. TCP binds 127.0.0.1 and only when a port is given."""
    if port is None:
        return {"path": str(sock)}
    return {"path": str(sock), "host": HOST, "port": port}


def parse_args(argv: list[str], home: Path) -> argparse.Namespace:
    """Each option takes its default from config.toml in the home, then from the command
    line. A key there is an option name without the dashes."""
    parser = argparse.ArgumentParser(
        prog="pewch",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Also: pewch service install [OPTIONS] runs the server as a service of this user;\n"
            "pewch hosts add NAME sets up pewch on an ssh host and connects this hub to it."
        ),
    )
    parser.add_argument(
        "--socket",
        type=a_path,
        default=home / "pewch.sock",
        help="Unix socket to listen on; its folder is made private to this user",
    )
    parser.add_argument(
        "--port",
        type=int,
        help="also listen on this TCP port on 127.0.0.1; every local account can reach it",
    )
    parser.add_argument("--db", type=a_path, default=home / "pewch.db")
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
        help="file for warnings and errors; default pewch.log next to the database",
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
        help="folder where other hosts forward their pewch socket, as NAME.sock",
    )
    parser.add_argument(
        "--name",
        default="",
        help="the name of this host on the page; without one, its chats show as here",
    )
    parser.add_argument(
        "--origin",
        action="append",
        default=[],
        help="an https origin whose pages may also write; repeatable",
    )
    parser.add_argument(
        "--tailscale-user",
        action="append",
        default=[],
        help="another Tailscale login that may use pewch through `tailscale serve`, besides the"
        " one that owns this machine; repeatable",
    )
    parser.add_argument(
        "--reload",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="restart the server when pewch source changes; open pages reload too",
    )
    config = home / "config.toml"
    if config.is_file():
        values = tomllib.loads(config.read_text(encoding="utf-8"))
        known = set(vars(parser.parse_args([])))
        defaults = {key.replace("-", "_"): value for key, value in values.items()}
        if unknown := sorted(set(defaults) - known):
            parser.error(f"{config}: unknown option {', '.join(unknown)}")
        parser.set_defaults(**defaults)
    args = parser.parse_args(argv)
    try:
        args.origin = sorted({an_origin(origin) for origin in args.origin})
        args.tailscale_user = sorted({a_login(login) for login in args.tailscale_user})
    except argparse.ArgumentTypeError as error:
        parser.error(str(error))
    return args


async def fetch_fonts(folder: Path) -> None:
    """Downloads each missing font file. A failure leaves the page on system fonts."""
    try:
        wrote = await asyncio.to_thread(fonts.fetch, folder)
    except (OSError, ValueError) as error:
        logging.warning("fonts: %s; the page uses system fonts", error)
        return
    if wrote:
        logging.info("fonts: downloaded %s", ", ".join(wrote))


def server_args(argv: list[str]) -> list[str]:
    """The options for the server that the supervisor runs. They turn reload off, which
    config.toml may turn on."""
    return [a for a in argv if a != "--reload"] + ["--no-reload"]


def service_main(argv: list[str], home: Path) -> None:
    parser = argparse.ArgumentParser(
        prog="pewch service",
        description="Run the server as a service of this user: systemd on Linux, launchd on macOS.",
    )
    parser.add_argument("action", choices=["install", "uninstall"])
    parser.add_argument(
        "options", nargs=argparse.REMAINDER, help="server options for the service, such as --reload"
    )
    args = parser.parse_args(argv)
    if args.action == "uninstall":
        if MAC:
            notes = launchd.uninstall(launchd.agent_folder())
        else:
            notes = systemd.uninstall(systemd.unit_folder())
    else:
        options = parse_args(args.options, home)
        running = options.socket.is_socket() and listening(options.socket)
        if MAC:
            here = "SSH_CONNECTION" not in os.environ
            config = home / "config.toml" if here and options.port is None else None
            log = home / "launchd.log"
            notes = launchd.install(args.options, launchd.agent_folder(), running, log, config)
        else:
            notes = systemd.install(args.options, systemd.unit_folder(), running)
    for note in notes:
        print(note)


def hosts_main(argv: list[str], home: Path) -> None:
    parser = argparse.ArgumentParser(
        prog="pewch hosts", description="Set up pewch on other hosts, and connect this hub to them."
    )
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("add", help="install pewch on an ssh host and connect to it").add_argument(
        "name", help="the host's name in ~/.ssh/config"
    )
    actions.add_parser("remove", help="stop connecting to a host").add_argument("name")
    actions.add_parser("list", help="the hosts and whether each is connected")
    args = parser.parse_args(argv)
    remotes = home / "remotes"
    if args.action == "add":
        add(args.name, remotes, installed_from(Path(__file__).resolve().parents[1]))
    elif args.action == "remove":
        remove(args.name, remotes)
    else:
        list_hosts(remotes, parse_args([], home).hosts)


def main() -> None:
    home = pewch_home()
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    if sys.argv[1:2] == ["service"]:
        service_main(sys.argv[2:], home)
        return
    if sys.argv[1:2] == ["hosts"]:
        hosts_main(sys.argv[2:], home)
        return
    args = parse_args(sys.argv[1:], home)
    plugin_packages = packages(home / "plugins")
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
    if args.reload:
        supervise(server_args(sys.argv[1:]), [p.resolve() for p in plugin_packages])
        return
    log_to_file(args.log_file or args.db.parent / "pewch.log")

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
    if swept := uploads.sweep(store):
        logging.info("removed %d unused uploads", swept)
    os.umask(0o077)
    hosts = Hosts(args.hosts, args.name, home / "remotes")
    connections = Connections(home / "remotes", args.hosts)
    font_dir = home / "fonts"
    app = create_app(
        store,
        plugins,
        syncer,
        chat,
        sessions,
        uploads,
        hosts,
        args.origin,
        fonts=font_dir,
        tailscale_users=args.tailscale_user,
    )

    async def lifecycle(app: web.Application):
        attached = await chat.attach()
        if attached:
            logging.info("attached to %d running chats", len(attached))
        syncer.start()
        keeper = asyncio.create_task(connections.run())
        font_task = asyncio.create_task(fetch_fonts(font_dir))
        yield
        font_task.cancel()
        keeper.cancel()
        await asyncio.gather(keeper, return_exceptions=True)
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
        # launchd appends stderr to a file that nothing shortens.
        access_log=None if MAC else access_logger,
        shutdown_timeout=5,
        print=lambda line: logging.info("%s", line),
    )


if __name__ == "__main__":
    main()
