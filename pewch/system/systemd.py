"""`pewch service install|uninstall`: run the server as a systemd user service on this host."""

from __future__ import annotations

import os
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path

from .service import RUNS_ELSEWHERE, Run, check, merged_path, run_command

NAME = "pewch.service"


def unit_folder() -> Path:
    config = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(config).expanduser() / "systemd" / "user"


def _escape(text: str) -> str:
    """systemd expands % specifiers and $ variables in a unit line; a doubled one stays literal."""
    return text.replace("%", "%%").replace("$", "$$")


def unit_text(server_args: Sequence[str], path: str, home: str = "") -> str:
    """The service runs this Python, so it keeps the install it came from. Only the main
    process gets the stop signal: each chat runs in its own process group and outlives a
    restart, and the server finds it again."""
    command = shlex.join([sys.executable, "-m", "pewch", *server_args])
    home_line = f'Environment="PEWCH_HOME={_escape(home)}"\n' if home else ""
    return (
        "[Unit]\n"
        "Description=Pewch: a chat UI for your coding agents\n"
        "\n"
        "[Service]\n"
        f"ExecStart={_escape(command)}\n"
        f'Environment="PATH={_escape(path)}"\n'
        f"{home_line}"
        "KillMode=process\n"
        "Restart=on-failure\n"
        "RestartSec=2\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def _unit_path(unit: Path) -> str:
    """The PATH that an installed unit gives the server, or "" when there is no unit."""
    try:
        lines = unit.read_text().splitlines()
    except OSError:
        return ""
    for line in lines:
        if line.startswith('Environment="PATH=') and line.endswith('"'):
            value = line[len('Environment="PATH=') : -1]
            return value.replace("$$", "$").replace("%%", "%")
    return ""


def install(
    server_args: Sequence[str], folder: Path, running_elsewhere: bool, run: Run = run_command
) -> list[str]:
    """Writes the unit, then starts it, or restarts it when it already runs. Returns notes."""
    active = run(["systemctl", "--user", "is-active", "--quiet", NAME]).returncode == 0
    if running_elsewhere and not active:
        raise SystemExit(RUNS_ELSEWHERE)
    folder.mkdir(parents=True, exist_ok=True)
    path = merged_path(os.environ.get("PATH", ""), _unit_path(folder / NAME))
    (folder / NAME).write_text(unit_text(server_args, path, os.environ.get("PEWCH_HOME", "")))
    check(run(["systemctl", "--user", "daemon-reload"]), "systemctl daemon-reload")
    check(run(["systemctl", "--user", "enable", NAME]), "systemctl enable")
    verb = "restart" if active else "start"
    check(run(["systemctl", "--user", verb, NAME]), f"systemctl {verb}")
    notes = [f"{verb}ed {NAME}; logs: journalctl --user -u pewch"]
    linger = run(["loginctl", "show-user", os.environ.get("USER", ""), "-p", "Linger"])
    if linger.stdout.strip() != "Linger=yes":
        enabled = run(["loginctl", "enable-linger"]).returncode == 0
        notes.append(
            "pewch now runs after you log out (loginctl enable-linger)"
            if enabled
            else "pewch stops when you log out; run `loginctl enable-linger` to keep it on"
        )
    return notes


def uninstall(folder: Path, run: Run = run_command) -> list[str]:
    run(["systemctl", "--user", "disable", "--now", NAME])
    (folder / NAME).unlink(missing_ok=True)
    check(run(["systemctl", "--user", "daemon-reload"]), "systemctl daemon-reload")
    return [f"removed {NAME}"]
