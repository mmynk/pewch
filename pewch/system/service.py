"""`pewch service install|uninstall`: run the server as a systemd user service on this host."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

NAME = "pewch.service"

Run = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def _run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    if shutil.which(argv[0]) is None:
        raise SystemExit(
            f"pewch service install sets up a systemd user service, and {argv[0]} is missing"
        )
    return subprocess.run(argv, capture_output=True, text=True, check=False)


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


def merged_path(new: str, old: str) -> str:
    """The new PATH, then each entry of the old one that the new one lacks. An install from a
    shell with a shorter PATH, such as one over ssh, so keeps what the user's terminal gave."""
    entries = [e for e in new.split(":") if e]
    entries += [e for e in old.split(":") if e and e not in entries]
    return ":".join(dict.fromkeys(entries))


def _check(result: subprocess.CompletedProcess[str], what: str) -> None:
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise SystemExit(f"{what} failed: {detail}")


def install(
    server_args: Sequence[str], folder: Path, running_elsewhere: bool, run: Run = _run
) -> list[str]:
    """Writes the unit, then starts it, or restarts it when it already runs. Returns notes."""
    active = run(["systemctl", "--user", "is-active", "--quiet", NAME]).returncode == 0
    if running_elsewhere and not active:
        raise SystemExit("a pewch server already runs outside the service; stop it first")
    folder.mkdir(parents=True, exist_ok=True)
    path = merged_path(os.environ.get("PATH", ""), _unit_path(folder / NAME))
    (folder / NAME).write_text(unit_text(server_args, path, os.environ.get("PEWCH_HOME", "")))
    _check(run(["systemctl", "--user", "daemon-reload"]), "systemctl daemon-reload")
    _check(run(["systemctl", "--user", "enable", NAME]), "systemctl enable")
    verb = "restart" if active else "start"
    _check(run(["systemctl", "--user", verb, NAME]), f"systemctl {verb}")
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


def uninstall(folder: Path, run: Run = _run) -> list[str]:
    run(["systemctl", "--user", "disable", "--now", NAME])
    (folder / NAME).unlink(missing_ok=True)
    _check(run(["systemctl", "--user", "daemon-reload"]), "systemctl daemon-reload")
    return [f"removed {NAME}"]
