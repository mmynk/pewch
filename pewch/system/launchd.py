"""`pewch service install|uninstall` on macOS: run the server as a LaunchAgent of this user."""

from __future__ import annotations

import os
import plistlib
import re
import socket
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from xml.parsers.expat import ExpatError

from .service import RUNS_ELSEWHERE, Run, check, merged_path, run_command

LABEL = "io.github.mmynk.pewch"
PORT = 8765
STOP_WAIT_S = 30.0
PID = re.compile(r"^\s*pid = \d+", re.MULTILINE)


def agent_folder() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def _domain() -> str:
    """The user's desktop login. Only there can an agent open the login Keychain."""
    return f"gui/{os.getuid()}"


def agent_plist(server_args: Sequence[str], path: str, log: Path, home: str = "") -> bytes:
    """When the server ends, launchd ends what is left of its process group. Each chat runs in
    its own process group and outlives a restart, and the server finds it again."""
    environment = {"PATH": path}
    if home:
        environment["PEWCH_HOME"] = home
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [sys.executable, "-m", "pewch", *server_args],
            "EnvironmentVariables": environment,
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},
            # macOS slows the CPU and disk of any other type, and the chats inherit that.
            "ProcessType": "Interactive",
            "StandardOutPath": "/dev/null",
            "StandardErrorPath": str(log),
        }
    )


def _agent_path(plist: Path) -> str:
    """The PATH that an installed agent gives the server, or "" when there is none."""
    try:
        return str(plistlib.loads(plist.read_bytes())["EnvironmentVariables"]["PATH"])
    except OSError, ValueError, KeyError, TypeError, ExpatError:
        return ""


def _stop(run: Run, target: str) -> None:
    """launchd refuses to load an agent whose old process still ends, so this waits for it."""
    run(["launchctl", "bootout", target])
    end = time.monotonic() + STOP_WAIT_S
    while run(["launchctl", "print", target]).returncode == 0:
        if time.monotonic() > end:
            raise SystemExit(f"{LABEL} did not stop in {STOP_WAIT_S:.0f} s")
        time.sleep(0.2)


def install(
    server_args: Sequence[str],
    folder: Path,
    running_elsewhere: bool,
    log: Path,
    new_config: Path | None = None,
    run: Run = run_command,
) -> list[str]:
    """Writes the agent, then starts it, or restarts it when it is already loaded. Gives
    new_config a port when it does not exist. Returns notes."""
    if run(["launchctl", "print", _domain()]).returncode != 0:
        raise SystemExit("log in on the Mac's own screen first; pewch runs in that login")
    target = f"{_domain()}/{LABEL}"
    state = run(["launchctl", "print", target])
    loaded = state.returncode == 0
    if running_elsewhere and not (loaded and PID.search(state.stdout)):
        raise SystemExit(RUNS_ELSEWHERE)
    folder.mkdir(parents=True, exist_ok=True)
    plist = folder / f"{LABEL}.plist"
    path = merged_path(os.environ.get("PATH", ""), _agent_path(plist))
    if loaded:
        _stop(run, target)
    notes = write_config(new_config) if new_config else []
    plist.write_bytes(agent_plist(server_args, path, log, os.environ.get("PEWCH_HOME", "")))
    check(run(["launchctl", "enable", target]), "launchctl enable")
    check(run(["launchctl", "bootstrap", _domain(), str(plist)]), "launchctl bootstrap")
    verb = "restarted" if loaded else "started"
    return [f"{verb} {LABEL}; errors: {log}", *notes, "pewch stops when you log out of the Mac"]


def uninstall(folder: Path, run: Run = run_command) -> list[str]:
    _stop(run, f"{_domain()}/{LABEL}")
    (folder / f"{LABEL}.plist").unlink(missing_ok=True)
    return [f"removed {LABEL}"]


def _in_use(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def write_config(config: Path) -> list[str]:
    """Gives a new install a port, because a browser cannot open a Unix socket. A config file
    that exists stays as it is."""
    if config.exists():
        return [f"no port is set, so a browser cannot open pewch; add port = {PORT} to {config}"]
    if _in_use(PORT):
        raise SystemExit(
            f"another program, such as an ssh tunnel, uses port {PORT};"
            f" write a free one to {config}, such as port = {PORT + 1}"
        )
    config.write_text(f"port = {PORT}\n")
    return [
        f"wrote port = {PORT} to {config}: every account on this Mac can reach pewch there",
        f"open http://localhost:{PORT}",
    ]
