"""Asks Tailscale who signed this machine in."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time
from collections.abc import Sequence

from .process import output

MAC_APP = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
TIMEOUT_S = 5.0
KEEP_S = 60.0

log = logging.getLogger(__name__)


def owner_login(status: str) -> str:
    """The lowercase login in the output of `tailscale status --json`, or "". A tagged machine
    belongs to no person, so it has none."""
    try:
        data = json.loads(status)
        if data["Self"].get("Tags"):
            return ""
        return str(data["User"][str(data["Self"]["UserID"])]["LoginName"]).strip().lower()
    except KeyError, TypeError, AttributeError, ValueError:
        return ""


class Owner:
    """The login of this machine's owner. An answer, also a failed one, holds for KEEP_S, so
    refused requests do not each start a process and a new sign-in still takes effect."""

    def __init__(self, command: Sequence[str] = ()):
        self._command = tuple(command)
        self._login = ""
        self._until = 0.0
        self._asking = asyncio.Lock()

    async def __call__(self) -> str:
        async with self._asking:
            if time.monotonic() >= self._until:
                self._login = owner_login(await self._status())
                self._until = time.monotonic() + KEEP_S
                if not self._login:
                    log.warning("Tailscale names no owner for this machine")
            return self._login

    async def _status(self) -> str:
        command = self._command or (shutil.which("tailscale") or MAC_APP,)
        env = {**os.environ, "TAILSCALE_BE_CLI": "1"}
        try:
            code, out = await output([*command, "status", "--json"], TIMEOUT_S, env)
        except TimeoutError:
            log.warning("tailscale status did not answer in %.0f s", TIMEOUT_S)
            return ""
        except OSError as err:
            log.warning("cannot ask Tailscale for this machine's owner: %s", err)
            return ""
        return out.decode(errors="replace") if code == 0 else ""
