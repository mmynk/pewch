"""The pewch servers on other hosts. A host's pewch socket arrives over ssh in a private folder
here, as `<name>.sock`, so this server opens no port. Either the hub keeps the ssh connection to
each host in its remotes folder, or a host forwards its own socket here. A request to
`/h/<name>/api/...` goes on to that host's `/api/...`."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import socket
from collections.abc import Callable
from pathlib import Path

import aiohttp
from aiohttp import web

NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
PASSED_HEADERS = ("Content-Type", "Accept", "Last-Event-ID")
RETURNED_HEADERS = ("Content-Type", "Cache-Control")
CONNECT_S = 5.0
SCAN_S = 5.0
"""Also bounds how long a host that forwards again waits for its old socket to go."""

log = logging.getLogger(__name__)


def listening(path: Path) -> bool:
    """False for a socket file that nothing listens on any more."""
    with socket.socket(socket.AF_UNIX) as probe:
        try:
            probe.connect(str(path))
        except (ConnectionRefusedError, FileNotFoundError):
            return False
    return True


def read_remotes(folder: Path | None) -> dict[str, str]:
    """Each file in the remotes folder names a host, and holds the path of the pewch socket
    there. A file with any other name or content is skipped."""
    if folder is None or not folder.is_dir():
        return {}
    remotes = {}
    for path in sorted(folder.iterdir()):
        if not NAME.fullmatch(path.name) or not path.is_file():
            continue
        remote = path.read_text(encoding="utf-8").strip()
        if remote.startswith("/") and not any(c.isspace() for c in remote):
            remotes[path.name] = remote
    return remotes


class Hosts:
    def __init__(self, folder: Path | None, name: str, remotes: Path | None = None):
        """With no folder, this server knows no other host."""
        self.folder = folder
        self.name = name
        self.remotes = remotes
        self._known: list[tuple[str, bool]] = []
        self._listeners: list[Callable[[list[str]], None]] = []
        self._open: set[aiohttp.ClientResponse] = set()
        if folder is not None:
            folder.mkdir(parents=True, exist_ok=True)
            os.chmod(folder, 0o700)

    def _socket(self, name: str) -> Path | None:
        if self.folder is None or not NAME.fullmatch(name):
            return None
        path = self.folder / f"{name}.sock"
        return path if path.is_socket() else None

    def names(self) -> list[str]:
        """The hosts in the remotes folder, and the other hosts whose ssh forward is up."""
        return sorted({name for name, _ in self.states()})

    def states(self) -> list[tuple[str, bool]]:
        """Each host with whether its socket is up. A socket that its ssh session left behind
        would make the next forward of that host fail, so it is removed."""
        if self.folder is None:
            return []
        up = self._up()
        down = set(read_remotes(self.remotes)) - set(up)
        return sorted([(name, True) for name in up] + [(name, False) for name in down])

    def _up(self) -> list[str]:
        assert self.folder is not None
        names = []
        for path in sorted(self.folder.glob("*.sock")):
            if not NAME.fullmatch(path.stem) or not path.is_socket():
                continue
            if listening(path):
                names.append(path.stem)
            else:
                log.info("host %s went away; removing its socket", path.stem)
                path.unlink(missing_ok=True)
        return names

    def on_change(self, listener: Callable[[list[str]], None]) -> None:
        self._listeners.append(listener)

    async def watch(self) -> None:
        """Runs until cancelled. Tells each listener when a host comes or goes."""
        while True:
            states = await asyncio.to_thread(self.states)
            if states != self._known:
                self._known = states
                names = sorted({name for name, _ in states})
                for listener in self._listeners:
                    listener(names)
            await asyncio.sleep(SCAN_S)

    async def forward(self, request: web.Request, name: str) -> web.StreamResponse:
        path = self._socket(name)
        if path is None and name in read_remotes(self.remotes):
            raise web.HTTPBadGateway(text=f"no ssh connection to {name} yet")
        if path is None:
            raise web.HTTPNotFound(text=f"no host {name}")
        # The router decodes %2e before it matches, and the host resolves the dots after.
        if {".", ".."} & set(request.match_info["path"].split("/")):
            raise web.HTTPNotFound(text="only the host's /api/ is reachable")
        rest = request.raw_path.removeprefix(f"/h/{name}")
        headers = {k: v for k in PASSED_HEADERS if (v := request.headers.get(k)) is not None}
        body = await request.read() if request.can_read_body else None
        # No kept connection: a host that forwards again gets a new socket at the same path.
        connector = aiohttp.UnixConnector(path=str(path), force_close=True)
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=CONNECT_S)
        try:
            async with (
                aiohttp.ClientSession(connector=connector, timeout=timeout) as session,
                session.request(
                    request.method, f"http://localhost{rest}", headers=headers, data=body
                ) as upstream,
            ):
                response = web.StreamResponse(
                    status=upstream.status,
                    headers={k: v for k in RETURNED_HEADERS if (v := upstream.headers.get(k))},
                )
                await response.prepare(request)
                self._open.add(upstream)
                try:
                    async for chunk in upstream.content.iter_any():
                        await response.write(chunk)
                except aiohttp.ClientError:
                    return response
                finally:
                    self._open.discard(upstream)
                await response.write_eof()
                return response
        except aiohttp.ClientConnectorError as err:
            raise web.HTTPBadGateway(text=f"host {name} does not answer") from err
        except aiohttp.ClientError as err:
            raise web.HTTPBadGateway(text=f"pewch on {name} does not answer") from err

    def close(self) -> None:
        """Ends every request that waits on a host, such as an event stream, so a shutdown
        does not wait for them."""
        for upstream in list(self._open):
            upstream.close()
