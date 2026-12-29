"""What the systemd and the launchd service share: `pewch service install|uninstall`."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Sequence

Run = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]

RUNS_ELSEWHERE = "a pewch server already runs outside the service; stop it first"


def run_command(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    if shutil.which(argv[0]) is None:
        raise SystemExit(f"pewch service needs {argv[0]}, which is missing here")
    return subprocess.run(argv, capture_output=True, text=True, check=False)


def check(result: subprocess.CompletedProcess[str], what: str) -> None:
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise SystemExit(f"{what} failed: {detail}")


def merged_path(new: str, old: str) -> str:
    """The new PATH, then each entry of the old one that the new one lacks. An install from a
    shell with a shorter PATH, such as one over ssh, so keeps what the user's terminal gave."""
    entries = [e for e in new.split(":") if e]
    entries += [e for e in old.split(":") if e and e not in entries]
    return ":".join(dict.fromkeys(entries))
