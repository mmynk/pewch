"""A small MCP client that talks JSON-RPC over the stdio of one long-lived server process."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

PROTOCOL_VERSION = "2024-11-05"
STREAM_LIMIT = 16 * 1024 * 1024


class McpError(RuntimeError):
    """A failed tool call. The message is safe to show in the UI."""


@dataclass(frozen=True)
class McpServer:
    command: tuple[str, ...]
    """Starts the server. When the server can limit its own tools, the command does it."""
    tools: tuple[str, ...]
    """The only tools the tracker calls. Keep each one read-only."""


class McpClient:
    """Starts the server on the first call and restarts it after it exits.

    It refuses a tool outside `tools` before the call reaches the server.
    """

    def __init__(self, command: Sequence[str], tools: Sequence[str], timeout: float = 60.0):
        self._argv = list(command)
        self._tools = frozenset(tools)
        self._timeout = timeout
        self._proc: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task[None] | None = None
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._ids = itertools.count(1)
        self._start_lock = asyncio.Lock()

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        if name not in self._tools:
            raise McpError(f"tool {name} is not in the allowed list")
        await self._ensure_started()
        reply = await self._request("tools/call", {"name": name, "arguments": arguments})
        result = reply.get("result")
        if not isinstance(result, dict):
            raise McpError(f"{name}: {_error_text(reply)}")
        text = "".join(
            part.get("text", "") for part in result.get("content", []) if part.get("type") == "text"
        )
        if result.get("isError"):
            raise McpError(f"{name}: {_tool_error_text(text)}")
        try:
            return json.loads(text)
        except ValueError as err:
            raise McpError(f"{name}: the tool did not return JSON") from err

    async def close(self) -> None:
        proc, reader = self._proc, self._reader
        self._proc = self._reader = None
        if reader:
            reader.cancel()
        if proc and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except TimeoutError:
                proc.kill()
                await proc.wait()
        self._fail_pending(McpError("the MCP server stopped"))

    async def _ensure_started(self) -> None:
        async with self._start_lock:
            if self._reader and not self._reader.done():
                return
            await self.close()
            log.info("starting MCP server: %s", " ".join(self._argv))
            try:
                self._proc = await asyncio.create_subprocess_exec(
                    *self._argv,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    limit=STREAM_LIMIT,
                )
            except OSError as err:
                raise McpError(f"cannot start {self._argv[0]}: {err}") from err
            self._reader = asyncio.ensure_future(self._read_loop(self._proc))
            try:
                reply = await self._request(
                    "initialize",
                    {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "tracker", "version": "0.1"},
                    },
                )
                if "result" not in reply:
                    raise McpError(f"initialize: {_error_text(reply)}")
                await self._write({"jsonrpc": "2.0", "method": "notifications/initialized"})
            except BaseException:
                await self.close()
                raise

    async def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        request_id = next(self._ids)
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            await self._write(
                {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
            )
            return await asyncio.wait_for(future, self._timeout)
        except TimeoutError as err:
            raise McpError(f"{method}: no answer in {self._timeout:.0f} s") from err
        finally:
            self._pending.pop(request_id, None)

    async def _write(self, message: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            raise McpError("the MCP server is not running")
        proc.stdin.write((json.dumps(message) + "\n").encode())
        try:
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as err:
            raise McpError("the MCP server closed its input") from err

    async def _read_loop(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                try:
                    message = json.loads(line)
                except ValueError:
                    log.debug("MCP server wrote a line that is not JSON: %.200r", line)
                    continue
                future = self._pending.get(message.get("id")) if isinstance(message, dict) else None
                if future and not future.done():
                    future.set_result(message)
        except (asyncio.LimitOverrunError, ValueError) as err:
            log.warning("MCP server output is too long: %s", err)
        finally:
            with contextlib.suppress(ProcessLookupError):
                if proc.returncode is None:
                    proc.kill()
            self._fail_pending(McpError("the MCP server exited"))

    def _fail_pending(self, error: McpError) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(error)


class Tools:
    """Sends each tool call to the one server that lists the tool."""

    def __init__(self, servers: Sequence[McpServer]):
        self._clients: dict[str, McpClient] = {}
        for server in servers:
            client = McpClient(server.command, server.tools)
            for tool in server.tools:
                if tool in self._clients:
                    raise ValueError(f"two MCP servers list the tool {tool}")
                self._clients[tool] = client

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        client = self._clients.get(name)
        if client is None:
            raise McpError(f"tool {name} is not in the allowed list")
        return await client.call_tool(name, arguments)

    async def close(self) -> None:
        for client in {id(c): c for c in self._clients.values()}.values():
            await client.close()


def _error_text(reply: dict[str, Any]) -> str:
    error = reply.get("error")
    if isinstance(error, dict):
        return str(error.get("message", "unknown error"))
    return "the reply has no result"


def _tool_error_text(text: str) -> str:
    try:
        payload = json.loads(text)
        return str(payload["content"]["error"])[:300]
    except (ValueError, KeyError, TypeError):
        return text[:300] or "the tool returned an error"
