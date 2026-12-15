"""The hub keeps one ssh connection to each host in its remotes folder. A connection carries
the host's pewch socket to `<name>.sock` in the hosts folder, and a lost one starts again,
after a wait that doubles up to two minutes. ssh never asks a question, so a host whose login
fails only waits for the next try."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Sequence
from pathlib import Path

from .hosts import read_remotes
from .system.process import die_with_parent

SSH_OPTIONS = (
    "-N",
    "-o", "BatchMode=yes",
    "-o", "ExitOnForwardFailure=yes",
    "-o", "StreamLocalBindUnlink=yes",
    "-o", "ServerAliveInterval=15",
    "-o", "ServerAliveCountMax=3",
    "-o", "ConnectTimeout=15",
    "-o", "ControlMaster=no",
    "-o", "ControlPath=none",
)  # fmt: skip
FIRST_WAIT_S = 1.0
LONGEST_WAIT_S = 120.0
STEADY_S = 60.0
"""A connection that stayed up this long starts the next wait at FIRST_WAIT_S again."""
SCAN_S = 5.0
STOP_GRACE_S = 5.0

log = logging.getLogger(__name__)


def ssh_command(ssh: Sequence[str], name: str, local: Path, remote: str) -> list[str]:
    return [*ssh, *SSH_OPTIONS, "-L", f"{local}:{remote}", name]


class Connections:
    def __init__(self, remotes: Path, hosts: Path, ssh: Sequence[str] = ("ssh",)):
        self.remotes = remotes
        self.hosts = hosts
        self.ssh = tuple(ssh)
        self._kept: dict[str, tuple[str, asyncio.Task[None]]] = {}

    async def run(self) -> None:
        """Runs until cancelled. A host that leaves the folder loses its connection."""
        try:
            while True:
                self.sync(await asyncio.to_thread(read_remotes, self.remotes))
                await asyncio.sleep(SCAN_S)
        finally:
            await self.close()

    def sync(self, wanted: dict[str, str]) -> None:
        for name, (remote, task) in list(self._kept.items()):
            if wanted.get(name) != remote:
                task.cancel()
                del self._kept[name]
        for name, remote in wanted.items():
            if name not in self._kept:
                self._kept[name] = (remote, asyncio.create_task(self._keep(name, remote)))

    async def close(self) -> None:
        tasks = [task for _, task in self._kept.values()]
        self._kept.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _keep(self, name: str, remote: str) -> None:
        loop = asyncio.get_running_loop()
        wait = FIRST_WAIT_S
        argv = ssh_command(self.ssh, name, self.hosts / f"{name}.sock", remote)
        while True:
            started = loop.time()
            code, detail = await self._connect(argv)
            if loop.time() - started >= STEADY_S:
                wait = FIRST_WAIT_S
            log.warning("ssh to %s ended (%s): %s; again in %.0f s", name, code, detail, wait)
            await asyncio.sleep(wait)
            wait = min(wait * 2, LONGEST_WAIT_S)

    async def _connect(self, argv: list[str]) -> tuple[int | None, str]:
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                preexec_fn=die_with_parent,
            )
        except OSError as err:
            return None, str(err)
        try:
            _, err = await proc.communicate()
        except asyncio.CancelledError:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), STOP_GRACE_S)
            except TimeoutError:
                proc.kill()
            raise
        lines = err.decode(errors="replace").strip().splitlines()
        return proc.returncode, lines[-1] if lines else "no message"
