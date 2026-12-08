import sys
from pathlib import Path

import pytest

from tracker.mcp import McpClient, McpError

FAKE = [sys.executable, "-I", str(Path(__file__).with_name("fake_mcp.py"))]


@pytest.fixture
async def client():
    c = McpClient(FAKE, ["Echo", "Fail", "Exit"], timeout=10)
    yield c
    await c.close()


async def test_call_returns_parsed_json_and_sends_the_tool_list(client):
    result = await client.call_tool("Echo", {"review_id": "PR-1"})
    assert result == {"args": {"review_id": "PR-1"}, "allowed": ["Echo", "Fail", "Exit"]}


async def test_tool_outside_the_list_never_reaches_the_server(client):
    with pytest.raises(McpError, match="not in the allowed list"):
        await client.call_tool("WriteReview", {})


async def test_tool_error_text_comes_back_as_mcp_error(client):
    with pytest.raises(McpError, match="Fail: boom"):
        await client.call_tool("Fail", {})


async def test_server_exit_fails_the_call_and_the_next_call_restarts_it(client):
    with pytest.raises(McpError, match="exited"):
        await client.call_tool("Exit", {})
    assert await client.call_tool("Echo", {"n": 2}) == {
        "args": {"n": 2},
        "allowed": ["Echo", "Fail", "Exit"],
    }


async def test_missing_command_is_an_mcp_error():
    c = McpClient(["/nonexistent/docs-mcp"], ["Echo"])
    with pytest.raises(McpError, match="cannot start"):
        await c.call_tool("Echo", {})
    await c.close()
