import asyncio

import pytest
from support import FAKE_CODEX

from pewch.agents import codex
from pewch.agents.codex import Codex, parse, tool_line
from pewch.agents.harness import Notice, TurnEnded
from pewch.chat.runner import ChatRunner


@pytest.fixture
async def runner(store, tmp_path):
    r = ChatRunner(store, {"codex": Codex(FAKE_CODEX)}, tmp_path, tmp_path / "run", timeout=20)
    yield r
    await r.close(keep=False)


async def until(check, what="condition"):
    for _ in range(200):
        if check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


async def finish(runner, chat_id):
    await until(lambda: not runner.running(chat_id), "the turn end")


def roles(store, chat_id):
    return [(m["role"], m["text"]) for m in store.chat_messages(chat_id)]


async def test_a_codex_chat_keeps_its_thread_in_a_new_process(runner, store):
    store.create_chat("c1", harness="codex")
    await runner.send("c1", "hello")
    await finish(runner, "c1")
    assert store.chat("c1")["session_id"] == "thread0-1"
    await runner.end("c1")
    await runner.send("c1", "again")
    await finish(runner, "c1")
    assert roles(store, "c1") == [
        ("user", "hello"),
        ("assistant", "turn 1: hello"),
        ("user", "again"),
        ("assistant", "turn 2: again"),
    ]


async def test_stop_takes_back_a_message_that_codex_has_not_answered(runner, store):
    store.create_chat("c1", harness="codex")
    await runner.send("c1", "HUSH what is a word?")
    await until(lambda: roles(store, "c1") == [("user", "HUSH what is a word?")], "the message")
    assert await runner.stop("c1", undo=True) == "HUSH what is a word?"
    assert roles(store, "c1") == []
    await runner.send("c1", "after")
    await finish(runner, "c1")
    assert roles(store, "c1") == [("user", "after"), ("assistant", "turn 1: after")]


async def test_a_message_sent_during_a_tool_joins_the_turn(runner, store):
    store.create_chat("c1", harness="codex")
    await runner.send("c1", "TOOL first")
    await until(lambda: runner.draft("c1") == "" and runner.running("c1"), "the turn")
    await runner.send("c1", "second")
    await finish(runner, "c1")
    assert roles(store, "c1") == [
        ("user", "TOOL first"),
        ("tool", "Bash ls -a"),
        ("user", "second"),
        ("assistant", "turn 1: TOOL first + second"),
    ]


async def test_a_missing_model_says_how_to_set_one(runner, store):
    store.create_chat("c1", harness="codex")
    await runner.send("c1", "NOMODEL")
    await finish(runner, "c1")
    assert roles(store, "c1") == [
        ("user", "NOMODEL"),
        ("error", "unexpected status 404 Not Found: The model 'x' does not exist"),
        ("error", codex.MODEL_HINT),
    ]


def test_a_failed_login_says_how_to_log_in():
    line = (
        b'{"method":"error","params":{"willRetry":false,'
        b'"error":{"message":"401","codexErrorInfo":"unauthorized"}}}'
    )
    assert parse(line) == [Notice("401", codex.LOGIN_HINT)]


def test_a_retried_error_waits_for_the_turn_end():
    line = b'{"method":"error","params":{"willRetry":true,"error":{"message":"busy"}}}'
    assert parse(line) == []
    done = b'{"method":"turn/completed","params":{"turn":{"status":"interrupted"}}}'
    assert parse(done) == [TurnEnded("Interrupted")]


def test_a_tool_shows_the_command_inside_the_shell():
    item = {"type": "commandExecution", "command": "/bin/zsh -lc 'git status\ngit log'"}
    assert tool_line(item) == "Bash git status"
    assert tool_line({"type": "mcpToolCall", "server": "docs", "tool": "Read"}) == "mcp__docs__Read"
    assert tool_line({"type": "fileChange", "changes": [{"path": "a"}, {"path": "b"}]}) == (
        "Edit a and 1 more"
    )
    assert tool_line({"type": "reasoning"}) == ""
