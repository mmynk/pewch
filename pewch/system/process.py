"""Helpers for the processes that pewch starts."""

from __future__ import annotations

import ctypes
import os
import signal

PR_SET_PDEATHSIG = 1
SYS_PIDFD_OPEN = 434  # the same number on x86_64 and arm64


def die_with_parent() -> None:
    """Runs in a new child before it starts its program: the kernel sends the child SIGTERM
    when its parent dies, so no child outlives a killed parent."""
    ctypes.CDLL(None).prctl(PR_SET_PDEATHSIG, signal.SIGTERM)


def pidfd_open(pid: int) -> int:
    """A file descriptor that turns readable when pid exits. Some Python builds have no
    os.pidfd_open on a kernel that has the system call, so this makes the call itself."""
    if hasattr(os, "pidfd_open"):
        return os.pidfd_open(pid)
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.syscall(SYS_PIDFD_OPEN, pid, 0)
    if fd < 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))
    return fd
