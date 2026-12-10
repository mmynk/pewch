import sys
from pathlib import Path

import pytest

from tracker.mcp import McpClient, McpError, McpServer, Tools

FAKE = [sys.executable, "-I", str(Path(__file__).with_name("fake_mcp.py"))]


@pytest.fixture
async def client():
    c = McpClient(
        [*FAKE, "--include-tools", "Echo,Fail,Exit"], ["Echo", "Fail", "Exit"], timeout=10
    )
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


async def test_tools_send_each_call_to_the_server_that_lists_it():
    tools = Tools(
        [
            McpServer((*FAKE, "--include-tools", "Echo"), ("Echo",)),
            McpServer((*FAKE, "--include-tools", "Fail"), ("Fail",)),
        ]
    )
    try:
        assert await tools.call_tool("Echo", {}) == {"args": {}, "allowed": ["Echo"]}
        with pytest.raises(McpError, match="Fail: boom"):
            await tools.call_tool("Fail", {})
        with pytest.raises(McpError, match="tool Exit is not in the allowed list"):
            await tools.call_tool("Exit", {})
    finally:
        await tools.close()


async def test_no_server_means_no_tool():
    with pytest.raises(McpError, match="not in the allowed list"):
        await Tools([]).call_tool("Echo", {})


def test_two_servers_cannot_list_one_tool():
    with pytest.raises(ValueError, match="two MCP servers list the tool Echo"):
        Tools([McpServer(("a",), ("Echo",)), McpServer(("b",), ("Echo",))])
