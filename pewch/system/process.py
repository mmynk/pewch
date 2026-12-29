"""Helpers for the processes that pewch starts."""

from __future__ import annotations

import asyncio
import ctypes
import os
import select
import signal
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

PR_SET_PDEATHSIG = 1
SYS_PIDFD_OPEN = 434  # the same number on x86_64 and arm64
CTL_KERN, KERN_PROCARGS2 = 1, 49
MAC_ARG_MAX = 1024 * 1024
MAC = sys.platform == "darwin"


def die_with_parent() -> None:
    """Runs in a new child before it starts its program: the kernel sends the child SIGTERM
    when its parent dies, so no child outlives a killed parent. macOS has no such signal. There,
    launchd ends the processes that a killed service leaves in its process group."""
    if not MAC:
        ctypes.CDLL(None).prctl(PR_SET_PDEATHSIG, signal.SIGTERM)


class ExitWatch:
    """Turns readable when pid exits, for select or an event loop. Raises ProcessLookupError
    when pid is already gone."""

    def __init__(self, pid: int):
        if MAC:
            self._queue = select.kqueue()
            event = select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)
            try:
                self._queue.control([event], 0, 0)
            except OSError:
                self._queue.close()
                raise
            self._fd = self._queue.fileno()
        else:
            self._fd = _pidfd_open(pid)

    def fileno(self) -> int:
        return self._fd

    def close(self) -> None:
        if MAC:
            self._queue.close()
        else:
            os.close(self._fd)


def _pidfd_open(pid: int) -> int:
    """Some Python builds have no os.pidfd_open on a kernel that has the system call, so this
    makes the call itself."""
    if hasattr(os, "pidfd_open"):
        return os.pidfd_open(pid)
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.syscall(SYS_PIDFD_OPEN, pid, 0)
    if fd < 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))
    return fd


def arguments(pid: int) -> list[bytes]:
    """The command line of a process of this user. Raises OSError when it is gone."""
    if MAC:
        return parse_procargs2(_procargs2(pid))
    return Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[:-1]


def _procargs2(pid: int) -> bytes:
    libc = ctypes.CDLL(None, use_errno=True)
    name = (ctypes.c_int * 3)(CTL_KERN, KERN_PROCARGS2, pid)
    data = ctypes.create_string_buffer(MAC_ARG_MAX)
    size = ctypes.c_size_t(MAC_ARG_MAX)
    if libc.sysctl(name, 3, data, ctypes.byref(size), None, ctypes.c_size_t(0)) != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))
    return data.raw[: size.value]


def parse_procargs2(data: bytes) -> list[bytes]:
    """The layout is the argument count, the program path, NUL padding, the arguments and then
    the environment."""
    count = int.from_bytes(data[:4], sys.byteorder)
    _, _, rest = data[4:].partition(b"\0")
    return rest.lstrip(b"\0").split(b"\0")[:count]


async def output(
    argv: Sequence[str], timeout_s: float, env: Mapping[str, str] | None = None
) -> tuple[int | None, bytes]:
    """The exit code and stdout of a command that gets no input. Raises OSError when it cannot
    start, and TimeoutError, after killing it, when it runs too long."""
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=env,
    )
    try:
        async with asyncio.timeout(timeout_s):
            out, _ = await proc.communicate()
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    return proc.returncode, out
