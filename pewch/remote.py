"""`pewch hosts add|remove|list`: set up pewch on another host from this hub, over ssh.

`add` builds this pewch from its source folder and installs that build on the host, so the
host runs the same code as the hub and needs no login to fetch it. It then starts pewch as a
service there, and names the host in the remotes folder, where the hub's server finds it and
connects. Commands on the host run in its login shell, so the service gets the PATH that a
terminal there has.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

from .hosts import NAME, listening, read_remotes

UV_INSTALL = "curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh"
FIND_UV = "command -v uv || { test -x ~/.local/bin/uv && echo ~/.local/bin/uv; }"
SOCKET_LINE = "PEWCH_SOCKET="

Run = Callable[..., subprocess.CompletedProcess[str]]


def _run(argv: Sequence[str], data: bytes | None = None) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(argv, input=data, capture_output=True, check=False)
    return subprocess.CompletedProcess(
        argv,
        result.returncode,
        result.stdout.decode(errors="replace"),
        result.stderr.decode(errors="replace"),
    )


def on_host(name: str, script: str) -> list[str]:
    """ssh runs the script in the host's login shell. BatchMode makes a failed login an error,
    not a question."""
    return ["ssh", "-o", "BatchMode=yes", name, f"$SHELL -lc {shlex.quote(script)}"]


def install_script(uv: str, wheel: str) -> str:
    """Reads the build from stdin, installs it as a uv tool, and starts the service. The last
    line names the socket that the service listens on."""
    return "\n".join(
        [
            "set -e",
            "dir=$(mktemp -d)",
            f'cat > "$dir/{wheel}"',
            f'{uv} tool install --force --reinstall --quiet "$dir/{wheel}"',
            'rm -rf "$dir"',
            f'"$({uv} tool dir --bin)/pewch" service install',
            f'echo "{SOCKET_LINE}${{PEWCH_HOME:-$HOME/.pewch}}/pewch.sock"',
        ]
    )


def _check(result: subprocess.CompletedProcess[str], what: str) -> str:
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise SystemExit(f"{what} failed: {detail[-1] if detail else result.returncode}")
    return result.stdout


def build(source: Path, out: Path, run: Run = _run) -> Path:
    if not (source / "pyproject.toml").is_file():
        raise SystemExit(f"{source} is not a pewch source folder, so this hub cannot build pewch")
    _check(
        run(["uv", "build", "--wheel", "--quiet", "--out-dir", str(out), str(source)]), "uv build"
    )
    wheels = sorted(out.glob("pewch-*.whl"))
    if not wheels:
        raise SystemExit("uv build made no wheel")
    return wheels[-1]


def add(
    name: str,
    remotes: Path,
    source: Path,
    run: Run = _run,
    ask: Callable[[str], str] = input,
    say: Callable[[str], None] = print,
) -> None:
    if not NAME.fullmatch(name):
        raise SystemExit(f"{name}: a host name has lowercase letters, digits and -")
    _check(run(["ssh", "-o", "BatchMode=yes", name, "true"]), f"ssh {name}")
    found = run(on_host(name, FIND_UV))
    uv = found.stdout.strip() if found.returncode == 0 else ""
    if not uv:
        if ask(f"{name} has no uv. Install it with {UV_INSTALL}? [y/N] ").strip().lower() != "y":
            raise SystemExit(f"pewch needs uv on {name}")
        _check(run(on_host(name, UV_INSTALL)), f"installing uv on {name}")
        uv = "~/.local/bin/uv"
    with tempfile.TemporaryDirectory() as out:
        wheel = build(source, Path(out), run)
        say(f"installing {wheel.name} on {name}")
        output = _check(
            run(on_host(name, install_script(uv, wheel.name)), data=wheel.read_bytes()),
            f"installing pewch on {name}",
        )
    lines = output.strip().splitlines()
    if not lines or not lines[-1].startswith(SOCKET_LINE):
        raise SystemExit(f"{name} did not say where pewch listens")
    for line in lines[:-1]:
        say(f"{name}: {line}")
    remotes.mkdir(parents=True, exist_ok=True)
    os.chmod(remotes, 0o700)
    (remotes / name).write_text(lines[-1].removeprefix(SOCKET_LINE) + "\n")
    say(f"added {name}; this hub connects to it within a few seconds")


def remove(name: str, remotes: Path, say: Callable[[str], None] = print) -> None:
    """Ends the hub's connection. pewch keeps running on the host."""
    path = remotes / name
    if not NAME.fullmatch(name) or not path.is_file():
        raise SystemExit(f"no host {name}")
    path.unlink()
    say(f"removed {name}; pewch still runs there")


def list_hosts(remotes: Path, hosts: Path, say: Callable[[str], None] = print) -> None:
    for name in read_remotes(remotes):
        sock = hosts / f"{name}.sock"
        say(f"{name}\t{'connected' if sock.is_socket() and listening(sock) else 'not connected'}")
