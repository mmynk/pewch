import asyncio

import pytest
from conftest import FAKE_CLAUDE

from tracker.chat import ChatError, ChatRunner, claude_args, tool_line


@pytest.fixture
def runner(store, tmp_path):
    return ChatRunner(store, FAKE_CLAUDE, tmp_path, timeout=20)


async def finish(runner, chat_id):
    for _ in range(200):
        if not runner.running(chat_id):
            return
        await asyncio.sleep(0.05)
    raise AssertionError("run did not finish")


def roles(store, chat_id):
    return [(m["role"], m["text"]) for m in store.chat_messages(chat_id)]


def test_args_allow_only_read_tools_and_no_mcp():
    args = claude_args("abc", resume=False)
    assert args[args.index("--tools") + 1] == "Read,Grep,Glob"
    assert args[args.index("--permission-mode") + 1] == "dontAsk"
    assert "--strict-mcp-config" in args
    assert "--mcp-config" not in args
    assert "Read(~/.aws/**)" in args[args.index("--disallowedTools") + 1]
    assert args[-2:] == ["--session-id", "abc"]
    assert claude_args("abc", resume=True)[-2:] == ["--resume", "abc"]


def test_tool_line_names_the_target():
    assert tool_line({"name": "Grep", "input": {"pattern": "alpha", "path": "/w"}}) == "Grep alpha"
    assert tool_line({"name": "Glob", "input": {}}) == "Glob"


async def test_first_message_starts_a_session_and_the_second_resumes_it(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "hello")
    await finish(runner, "c1")
    await runner.send("c1", "again")
    await finish(runner, "c1")
    assert roles(store, "c1") == [
        ("user", "hello"),
        ("tool", "Read /x/note.txt"),
        ("assistant", "new: hello"),
        ("user", "again"),
        ("tool", "Read /x/note.txt"),
        ("assistant", "resume: again"),
    ]
    chat = store.chat("c1")
    assert (chat["title"], chat["state"], chat["session_started"]) == ("hello", "idle", True)


async def test_error_result_is_shown(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "FAIL")
    await finish(runner, "c1")
    assert roles(store, "c1")[-1] == ("error", "model error")
    assert store.chat("c1")["state"] == "idle"


async def test_crash_shows_the_last_stderr_line(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "CRASH")
    await finish(runner, "c1")
    assert roles(store, "c1")[-1] == ("error", "Claude exit 2. fatal: no credentials")
    assert store.chat("c1")["session_started"] is False


async def test_second_message_while_running_is_refused_and_stop_ends_the_run(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "SLOW")
    await asyncio.sleep(0.5)
    with pytest.raises(ChatError, match="still answering"):
        await runner.send("c1", "more")
    await runner.stop("c1")
    await finish(runner, "c1")
    assert roles(store, "c1")[-1] == ("error", "Claude stopped.")


@pytest.mark.parametrize(("text", "message"), [("   ", "empty"), ("x" * 20_001, "longer than")])
async def test_bad_messages_are_refused(runner, store, text, message):
    store.create_chat("c1")
    with pytest.raises(ChatError, match=message):
        await runner.send("c1", text)
    assert store.chat_messages("c1") == []


async def test_unknown_chat_is_refused(runner):
    with pytest.raises(ChatError, match="no such chat"):
        await runner.send("nope", "hi")


async def test_missing_command_is_an_error_message(store, tmp_path):
    runner = ChatRunner(store, ["/nonexistent/claude"], tmp_path)
    store.create_chat("c1")
    await runner.send("c1", "hi")
    await finish(runner, "c1")
    assert roles(store, "c1")[-1][1].startswith("cannot start Claude")
