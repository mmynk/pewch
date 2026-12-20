"""`pewch hosts add|remove|list`: set up pewch on another host from this hub, over ssh.

`add` installs the same pewch as the hub on the host. A hub that runs from a source folder
builds it and sends the build over ssh. A hub that uv installed from git has the host install
the same commit. It then starts pewch as a service there, and names the host in the remotes
folder, where the hub's server finds it and connects. Commands on the host run in its login
shell, so the service gets the PATH that a terminal there has.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from importlib import metadata
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .hub import NAME, listening, read_remotes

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


def install_script(uv: str, source: str) -> str:
    """Installs pewch as a uv tool and starts the service. A source ending in .whl is the
    build, read from stdin; any other is what uv installs from, such as a git URL. The last
    line names the socket that the service listens on."""
    if source.endswith(".whl"):
        lines = [
            "dir=$(mktemp -d)",
            f'cat > "$dir/{source}"',
            f'{uv} tool install --force --reinstall --quiet "$dir/{source}"',
            'rm -rf "$dir"',
        ]
    else:
        lines = [f"{uv} tool install --force --reinstall --quiet {shlex.quote(source)}"]
    return "\n".join(
        [
            "set -e",
            *lines,
            f'"$({uv} tool dir --bin)/pewch" service install',
            f'echo "{SOCKET_LINE}${{PEWCH_HOME:-$HOME/.pewch}}/pewch.sock"',
        ]
    )


def installed_from(root: Path, direct_url: str | None = None) -> Path | str:
    """Where this pewch comes from: a source folder to build, or the git URL and commit that
    uv installed it from. `root` is the folder above the package."""
    if (root / "pyproject.toml").is_file():
        return root
    if direct_url is None:
        try:
            direct_url = metadata.distribution("pewch").read_text("direct_url.json")
        except metadata.PackageNotFoundError:
            direct_url = None
    try:
        info = json.loads(direct_url or "{}")
    except ValueError:
        info = {}
    url, vcs = str(info.get("url", "")), info.get("vcs_info") or {}
    if vcs.get("vcs") == "git" and vcs.get("commit_id"):
        return f"git+{url}@{vcs['commit_id']}"
    folder = Path(unquote(urlsplit(url).path)) if url.startswith("file://") else None
    if folder and (folder / "pyproject.toml").is_file():
        return folder
    raise SystemExit(
        "this pewch comes from neither git nor a source folder, so the hub cannot install"
        " the same pewch on a host"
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
    source: Path | str,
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
    if isinstance(source, str):
        say(f"installing {source} on {name}")
        output = _check(
            run(on_host(name, install_script(uv, source))), f"installing pewch on {name}"
        )
    else:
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
