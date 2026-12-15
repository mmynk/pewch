"""`--reload`: run the server in a child process and restart it when the package source changes."""

from __future__ import annotations

import ctypes
import logging
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

log = logging.getLogger(__name__)

PACKAGE = Path(__file__).parent
WATCHED = frozenset({".py", ".js", ".css", ".html"})
STOP_GRACE_S = 10.0
PR_SET_PDEATHSIG = 1


def snapshot(root: Path = PACKAGE) -> dict[str, int]:
    return {
        str(path): path.stat().st_mtime_ns
        for path in root.rglob("*")
        if path.suffix in WATCHED and "__pycache__" not in path.parts and path.is_file()
    }


def syntax_error(root: Path = PACKAGE) -> str | None:
    """The first syntax error in the package. Writes no bytecode files."""
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        try:
            compile(path.read_text(encoding="utf-8"), str(path), "exec")
        except SyntaxError as err:
            return f"{path.name}:{err.lineno}: {err.msg}"
    return None


def supervise(child_args: Sequence[str], extra: Sequence[Path] = (), poll_s: float = 1.0) -> None:
    """Also watches each folder in `extra`. A syntax error keeps the running server, so a
    half-saved file never stops the service."""
    argv = [sys.executable, "-m", "pewch", *child_args]
    roots = [PACKAGE, *extra]
    child = _spawn(argv)
    seen = _snapshot_all(roots)
    stopping = False

    def stop(*_: object) -> None:
        """Only marks the stop. A signal that comes during the stop must not start it again."""
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log.info("reload: watching %s", ", ".join(map(str, roots)))
    try:
        while not stopping:
            time.sleep(poll_s)
            if (code := child.poll()) is not None and not stopping:
                log.error("reload: the server exited with %s", code)
                raise SystemExit(code or 1)
            now = _snapshot_all(roots)
            if stopping or now == seen:
                continue
            seen = now
            error = next((e for root in roots if (e := syntax_error(root))), None)
            if error:
                log.error("reload: not restarting, %s", error)
                continue
            log.info("reload: source changed, restarting the server")
            _end(child)
            child = _spawn(argv)
    finally:
        _end(child)


def _spawn(argv: list[str]) -> subprocess.Popen[bytes]:
    """The kernel stops the server when the supervisor dies, so no old server keeps the socket."""

    def die_with_parent() -> None:
        ctypes.CDLL(None).prctl(PR_SET_PDEATHSIG, signal.SIGTERM)

    return subprocess.Popen(argv, preexec_fn=die_with_parent)


def _snapshot_all(roots: Sequence[Path]) -> dict[str, int]:
    return {path: mtime for root in roots for path, mtime in snapshot(root).items()}


def _end(child: subprocess.Popen[bytes]) -> None:
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(STOP_GRACE_S)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
