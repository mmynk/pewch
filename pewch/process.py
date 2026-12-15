"""Helpers for the processes that pewch starts."""

from __future__ import annotations

import ctypes
import signal

PR_SET_PDEATHSIG = 1


def die_with_parent() -> None:
    """Runs in a new child before it starts its program: the kernel sends the child SIGTERM
    when its parent dies, so no child outlives a killed parent."""
    ctypes.CDLL(None).prctl(PR_SET_PDEATHSIG, signal.SIGTERM)
