import asyncio
import json
import os
import signal
import sys

import pytest
from support import FAKE_CLAUDE, exists

from pewch.agents import claude
from pewch.agents.claude import Claude, claude_args, interrupt_line, tool_line, user_line
from pewch.agents.harness import Started
from pewch.chat import runner as chat_mod
from pewch.chat.runner import ChatError, ChatRunner


@pytest.fixture
async def runner(store, tmp_path):
    r = ChatRunner(store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run")
    yield r
    await r.close(keep=False)


async def until(check, what="condition"):
    for _ in range(200):
        if check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"{what} did not happen")


async def finish(runner, chat_id):
    await until(lambda: not runner.running(chat_id), "the turn end")


def roles(store, chat_id):
    return [(m["role"], m["text"]) for m in store.chat_messages(chat_id)]


def test_args_stream_both_ways_in_auto_mode_without_prompts():
    args = claude_args("abc", resume=False)
    assert args[args.index("--input-format") + 1] == "stream-json"
    assert args[args.index("--output-format") + 1] == "stream-json"
    assert "--replay-user-messages" in args
    assert "--include-partial-messages" in args
    assert args[args.index("--permission-mode") + 1] == "auto"
    assert args[args.index("--permission-prompts") + 1] == "none"
    assert args[-2:] == ["--session-id", "abc"]
    assert claude_args("abc", resume=True)[-2:] == ["--resume", "abc"]


def test_input_lines_match_the_stream_json_protocol():
    assert user_line("hi") == b'{"type": "user", "message": {"role": "user", "content": "hi"}}\n'
    assert interrupt_line("r1") == (
        b'{"type": "control_request", "request_id": "r1", "request": {"subtype": "interrupt"}}\n'
    )


def test_tool_line_names_the_target():
    assert tool_line({"name": "Grep", "input": {"pattern": "alpha", "path": "/w"}}) == "Grep alpha"
    assert tool_line({"name": "Glob", "input": {}}) == "Glob"
    bash = {"name": "Bash", "input": {"command": "ls -la\npwd", "description": "List files"}}
    assert tool_line(bash) == "Bash List files"
    assert tool_line({"name": "Bash", "input": {"command": "ls -la\npwd"}}) == "Bash ls -la"


async def test_one_process_answers_every_message_in_a_chat(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "hello")
    await finish(runner, "c1")
    await runner.send("c1", "again")
    await finish(runner, "c1")
    assert roles(store, "c1") == [
        ("user", "hello"),
        ("tool", "Read /x/note.txt"),
        ("assistant", "new 1: hello"),
        ("user", "again"),
        ("tool", "Read /x/note.txt"),
        ("assistant", "new 2: again"),
    ]
    chat = store.chat("c1")
    assert (chat["title"], chat["state"], chat["session_started"]) == ("Named: hello", "idle", True)


async def test_claude_reads_a_named_pipe_and_writes_a_file_not_pewch(runner, store, tmp_path):
    store.create_chat("c1")
    await runner.send("c1", "hello")
    await finish(runner, "c1")
    pid = runner._live["c1"].proc.pid
    folder = tmp_path / "run" / "c1"
    if sys.platform == "linux":
        assert os.readlink(f"/proc/{pid}/fd/0") == str(folder / "in")
        assert os.readlink(f"/proc/{pid}/fd/1") == str(folder / "out.jsonl")
    assert os.getpgid(pid) == pid
    assert oct(folder.stat().st_mode & 0o777) == "0o700"


async def test_the_folder_goes_when_the_process_ends(store, tmp_path):
    runner = ChatRunner(
        store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run", idle_s=0.1
    )
    store.create_chat("c1")
    await runner.send("c1", "hello")
    await finish(runner, "c1")
    await until(lambda: not runner._live, "the idle exit")
    assert not (tmp_path / "run" / "c1").exists()


async def test_a_chat_id_that_is_not_a_plain_name_is_refused(runner, store):
    store.create_chat("../c1")
    with pytest.raises(ChatError, match="safe folder name"):
        await runner.send("../c1", "hi")


async def test_idle_process_ends_and_the_next_message_resumes_the_session(store, tmp_path):
    runner = ChatRunner(
        store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run", idle_s=0.1
    )
    store.create_chat("c1")
    await runner.send("c1", "hello")
    await finish(runner, "c1")
    await until(lambda: not runner._live, "the idle exit")
    await runner.send("c1", "again")
    await finish(runner, "c1")
    await runner.close(keep=False)
    assert roles(store, "c1")[-1] == ("assistant", "resume 1: again")


async def test_drafts_stream_the_answer_and_end_empty(runner, store):
    drafts = []
    runner.on_draft(lambda chat_id, text: drafts.append((chat_id, text)))
    store.create_chat("c1")
    await runner.send("c1", "hello there")
    await finish(runner, "c1")
    await asyncio.sleep(chat_mod.DRAFT_EVERY_S * 2)
    assert any(text.startswith("new 1:") for _, text in drafts)
    assert drafts[-1] == ("c1", "")
    assert runner.draft("c1") == ""


async def test_stop_interrupts_the_turn_and_keeps_the_process(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "SLOW")
    await until(lambda: runner.draft("c1").startswith("tick"), "the first words")
    await runner.send("c1", "queued before the stop")
    await runner.stop("c1")
    with pytest.raises(ChatError, match="stopping"):
        await runner.send("c1", "more")
    await finish(runner, "c1")
    assert roles(store, "c1")[-2:] == [("assistant", "tick tick"), ("error", "Stopped.")]
    await runner.send("c1", "after")
    await finish(runner, "c1")
    assert roles(store, "c1")[-1] == ("assistant", "new 2: after")


async def test_a_repeated_send_id_gives_one_message(runner, store):
    store.create_chat("c1")
    await asyncio.gather(*(runner.send("c1", "SLOW", "a") for _ in range(3)))
    await runner.send("c1", "next", "b")
    await runner.send("c1", "next", "b")
    assert [q["text"] for q in runner.queued("c1") if q["cancellable"]] == ["next"]
    assert roles(store, "c1") == [("user", "SLOW")]


async def test_messages_that_claude_has_not_read_outlive_a_restart(store, tmp_path):
    first = ChatRunner(store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run")
    store.create_chat("c1")
    await first.send("c1", "SLOWER", "a")
    await first.send("c1", "held", "b")
    await first.send("c1", "cancelled", "c")
    assert first.cancel_queued("c1", "q2") == ["cancelled"]
    await first.close()
    second = ChatRunner(store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run")
    await second.attach()
    assert [q["text"] for q in second.queued("c1")] == ["held"]
    for text, send_id in (("SLOWER", "a"), ("held", "b"), ("cancelled", "c")):
        await second.send("c1", text, send_id)
    assert [(q["id"], q["text"]) for q in second.queued("c1")] == [("q1", "held")]
    await second.send("c1", "newer", "d")
    assert [q["id"] for q in second.queued("c1")] == ["q1", "q2"]
    await finish(second, "c1")
    await second.send("c1", "held", "b")
    users = [text for role, text in roles(store, "c1") if role == "user"]
    assert users == ["SLOWER", "held", "newer"]
    await second.close(keep=False)


async def test_a_message_that_claude_never_read_stays_in_the_chat_when_claude_dies(store, tmp_path):
    first = ChatRunner(store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run")
    store.create_chat("c1")
    await first.send("c1", "SLOWER")
    await until(lambda: first.draft("c1"), "the first words")
    await first.send("c1", "held")
    pid = first._live["c1"].proc.pid
    await first.close()
    os.killpg(pid, signal.SIGKILL)
    await until(lambda: not exists(pid), "the exit")
    second = ChatRunner(store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run")
    await second.attach()
    await until(lambda: not second.owns("c1"), "the end of the old process")
    assert roles(store, "c1") == [
        ("user", "SLOWER"),
        ("tool", "Read /x/note.txt"),
        ("user", "held"),
        ("error", "Claude stopped before it read the last message."),
    ]
    assert store.chat("c1")["state"] != "running"


async def test_undo_before_any_output_takes_back_the_message(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "HUSH what is a word?")
    await until(lambda: roles(store, "c1") == [("user", "HUSH what is a word?")], "the message")
    assert await runner.stop("c1", undo=True) == "HUSH what is a word?"
    assert roles(store, "c1") == []
    await runner.send("c1", "after")
    await finish(runner, "c1")
    assert roles(store, "c1") == [
        ("user", "after"),
        ("tool", "Read /x/note.txt"),
        ("assistant", "new 2: after"),
    ]


async def test_undo_after_output_keeps_the_message(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "SLOW")
    await until(lambda: runner.draft("c1").startswith("tick"), "the first words")
    assert await runner.stop("c1", undo=True) is None
    await finish(runner, "c1")
    assert roles(store, "c1") == [
        ("user", "SLOW"),
        ("assistant", "tick tick"),
        ("error", "Stopped."),
    ]


async def test_undo_that_claude_refuses_is_a_plain_stop(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "HUSH KEEP")
    await until(lambda: roles(store, "c1") == [("user", "HUSH KEEP")], "the message")
    assert await runner.stop("c1", undo=True) is None
    await finish(runner, "c1")
    assert roles(store, "c1") == [("user", "HUSH KEEP"), ("error", "Stopped.")]


async def test_a_message_during_a_turn_is_read_in_that_turn(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "WAIT")
    await asyncio.sleep(0.3)
    await runner.send("c1", "and this")
    assert runner.running("c1")
    await finish(runner, "c1")
    assert roles(store, "c1")[-1] == ("assistant", "new 1: WAIT + and this")
    assert [r for r, _ in roles(store, "c1")] == ["user", "tool", "tool", "user", "assistant"]
    assert roles(store, "c1")[3] == ("user", "and this")


async def test_a_message_after_the_last_step_gets_its_own_turn(runner, store, monkeypatch):
    states = []
    record = store.set_chat_state
    monkeypatch.setattr(
        store, "set_chat_state", lambda c, s, **kw: (states.append(s), record(c, s, **kw))
    )
    store.create_chat("c1")
    await runner.send("c1", "SLOWER")
    await until(lambda: runner.draft("c1"), "the first words")
    await runner.send("c1", "next")
    assert runner.queued("c1") == [{"id": "q1", "text": "next", "cancellable": True}]
    assert "next" not in [t for _, t in roles(store, "c1")]
    await finish(runner, "c1")
    assert [m for m in roles(store, "c1") if m[0] == "assistant"] == [
        ("assistant", "new 1: SLOWER"),
        ("assistant", "new 2: next"),
    ]
    assert runner.queued("c1") == []
    assert store.chat("c1")["state"] == "idle"
    assert states.index("idle") == len(states) - 1


async def test_a_held_message_can_be_taken_back(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "SLOW")
    await until(lambda: runner.draft("c1"), "the first words")
    await runner.send("c1", "one")
    await runner.send("c1", "two")
    assert runner.cancel_queued("c1", "q2") == ["two"]
    assert runner.cancel_queued("c1", "q2") == []
    assert [q["text"] for q in runner.queued("c1")] == ["one"]
    assert runner.cancel_queued("c1") == ["one"]
    await runner.stop("c1")
    await finish(runner, "c1")
    assert "one" not in [t for _, t in roles(store, "c1")]


async def test_a_held_message_moves_its_chat_when_sent_not_when_delivered(runner, store):
    store.create_chat("c1")
    store.create_chat("c2")
    await runner.send("c1", "SLOWER")
    await until(lambda: runner.draft("c1"), "the first words")
    store.add_chat_message("c2", "user", "newer")
    assert [c["id"] for c in store.chats()] == ["c2", "c1"]
    await runner.send("c1", "one")
    assert [c["id"] for c in store.chats()] == ["c1", "c2"]
    store.add_chat_message("c2", "user", "newest")
    await finish(runner, "c1")
    assert ("user", "one") in roles(store, "c1")
    assert [c["id"] for c in store.chats()] == ["c2", "c1"]


async def test_a_delivered_message_cannot_be_taken_back(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "WAIT")
    await runner.send("c1", "late")
    await until(lambda: not runner.queued("c1") or not runner.queued("c1")[0]["cancellable"])
    assert runner.cancel_queued("c1") == []
    await finish(runner, "c1")
    assert roles(store, "c1")[-1] == ("assistant", "new 1: WAIT + late")


async def test_stop_kills_a_process_that_ignores_the_interrupt(runner, store, monkeypatch):
    monkeypatch.setattr(chat_mod, "STOP_GRACE_S", 0.3)
    store.create_chat("c1")
    await runner.send("c1", "DEAF")
    await until(lambda: runner.draft("c1"), "the first words")
    await runner.stop("c1")
    await finish(runner, "c1")
    assert roles(store, "c1")[-1] == ("error", "Claude stopped.")
    await runner.send("c1", "after")
    await finish(runner, "c1")
    assert roles(store, "c1")[-1] == ("assistant", "resume 1: after")


async def test_the_idle_limit_does_not_end_a_turn_that_claude_starts_by_itself(store, tmp_path):
    runner = ChatRunner(
        store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run", idle_s=0.65
    )
    store.create_chat("c1")
    await runner.send("c1", "LATER")
    await finish(runner, "c1")
    await until(lambda: runner.running("c1"), "the second turn")
    await finish(runner, "c1")
    assert roles(store, "c1")[-1] == ("assistant", "later: done")
    await runner.close(keep=False)


async def test_error_result_is_shown(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "FAIL")
    await finish(runner, "c1")
    assert roles(store, "c1")[-1] == ("error", "model error")
    assert store.chat("c1")["state"] == "idle"


async def test_a_blocked_tool_call_shows_its_command(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "DENY")
    await finish(runner, "c1")
    assert roles(store, "c1")[-2:] == [
        ("assistant", "new 1: DENY"),
        ("error", "Blocked: Bash git push"),
    ]


def test_a_blocked_call_without_a_command_uses_its_input():
    denial = {"tool_name": "Write", "tool_input": {"file_path": "/x/a.txt", "content": "y"}}
    assert claude.blocked_line(denial) == "Blocked: Write /x/a.txt"


async def test_a_claude_code_notice_shows_once_as_an_error(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "NOLOGIN")
    await finish(runner, "c1")
    assert roles(store, "c1") == [
        ("user", "NOLOGIN"),
        ("error", "Not logged in · Please run /login"),
        ("error", claude.LOGIN_HINT),
    ]


async def test_a_local_command_ends_its_turn_and_the_next_message_goes_out(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "/model opus")
    await runner.send("c1", "hello")
    await finish(runner, "c1")
    assert [m for m in roles(store, "c1") if m[0] != "tool"] == [
        ("user", "/model opus"),
        ("assistant", "Set model to opus"),
        ("user", "hello"),
        ("assistant", "new 2: hello"),
    ]
    assert store.chat("c1")["state"] == "idle"


async def test_a_local_command_sent_during_a_turn_shows_in_the_chat(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "hello")
    await runner.send("c1", "/model opus")
    await finish(runner, "c1")
    assert roles(store, "c1")[-2:] == [
        ("user", "/model opus"),
        ("assistant", "Set model to opus"),
    ]


async def test_crash_shows_the_last_stderr_line(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "CRASH")
    await finish(runner, "c1")
    assert roles(store, "c1")[-1] == ("error", "Claude exit 2. fatal: no credentials")
    assert store.chat("c1")["state"] == "idle"


async def test_a_new_chat_over_the_limit_ends_an_idle_process(runner, store, monkeypatch):
    monkeypatch.setattr(chat_mod, "MAX_LIVE", 1)
    store.create_chat("c1")
    store.create_chat("c2")
    await runner.send("c1", "hello")
    await finish(runner, "c1")
    await runner.send("c2", "hi")
    await finish(runner, "c2")
    await until(lambda: list(runner._live) == ["c2"], "the idle exit")
    assert roles(store, "c1")[-1] == ("assistant", "new 1: hello")


async def test_a_new_chat_is_refused_when_every_process_is_answering(runner, store, monkeypatch):
    monkeypatch.setattr(chat_mod, "MAX_LIVE", 1)
    store.create_chat("c1")
    store.create_chat("c2")
    await runner.send("c1", "SLOW")
    with pytest.raises(ChatError, match="1 chats are answering"):
        await runner.send("c2", "hi")
    assert store.chat_messages("c2") == []


async def test_close_ends_every_process(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "SLOW")
    await until(lambda: runner.draft("c1"), "the first words")
    proc = runner._live["c1"].proc
    await runner.close(keep=False)
    assert not proc.alive
    assert not runner._live


@pytest.mark.parametrize(("text", "message"), [("   ", "empty"), ("x" * 20_001, "longer than")])
async def test_bad_messages_are_refused(runner, store, text, message):
    store.create_chat("c1")
    with pytest.raises(ChatError, match=message):
        await runner.send("c1", text)
    assert store.chat_messages("c1") == []


async def test_unknown_chat_is_refused(runner):
    with pytest.raises(ChatError, match="no such chat"):
        await runner.send("nope", "hi")


async def test_missing_command_is_refused_and_keeps_no_message(store, tmp_path):
    runner = ChatRunner(
        store, {"claude": Claude(["/nonexistent/claude"])}, tmp_path, tmp_path / "run"
    )
    store.create_chat("c1")
    with pytest.raises(ChatError, match="cannot start Claude"):
        await runner.send("c1", "hi")
    assert store.chat_messages("c1") == []


async def test_two_messages_at_once_start_one_process(runner, store):
    store.create_chat("c1")
    await asyncio.gather(runner.send("c1", "hello"), runner.send("c1", "again"))
    assert len(runner._live) == 1
    await finish(runner, "c1")
    assert [m for m in roles(store, "c1") if m[0] == "assistant"] == [
        ("assistant", "new 1: hello"),
        ("assistant", "new 2: again"),
    ]


async def test_a_message_right_after_an_idle_exit_starts_a_new_process(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "hello")
    await finish(runner, "c1")
    old = runner._live["c1"].proc
    runner._retire(runner._live["c1"])
    await runner.send("c1", "again")
    assert not old.alive
    await finish(runner, "c1")
    assert roles(store, "c1")[-1] == ("assistant", "resume 1: again")


def test_fork_args_name_the_source_and_the_new_session():
    assert claude_args("new", resume=False, fork_from="old")[-5:] == [
        "--resume",
        "old",
        "--fork-session",
        "--session-id",
        "new",
    ]
    assert claude_args("new", resume=True, fork_from="old")[-2:] == ["--resume", "new"]


async def test_a_chat_runs_in_its_own_folder_and_a_branch_forks(runner, store, tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    store.create_chat("c1", cwd=str(folder), fork_from="old")
    await runner.send("c1", "WHERE")
    await finish(runner, "c1")
    assert roles(store, "c1")[-1] == ("assistant", f"fork 1: {folder}")
    assert store.chat("c1")["session_started"] is True


async def test_a_missing_folder_is_refused(runner, store, tmp_path):
    store.create_chat("c1", cwd=str(tmp_path / "gone"))
    with pytest.raises(ChatError, match="does not exist"):
        await runner.send("c1", "hi")


async def test_a_session_live_in_another_process_is_refused(store, tmp_path):
    asked = []

    async def live_elsewhere(session_id):
        asked.append(session_id)
        return True

    runner = ChatRunner(
        store,
        {"claude": Claude(FAKE_CLAUDE)},
        tmp_path,
        tmp_path / "run",
        live_elsewhere=live_elsewhere,
    )
    store.create_chat("c1", session_started=True)
    with pytest.raises(ChatError, match="open in another Claude process"):
        await runner.send("c1", "hi")
    store.create_chat("c2")
    await runner.send("c2", "hi")
    await finish(runner, "c2")
    await runner.close(keep=False)
    assert asked == ["c1"]
    assert store.chat_messages("c1") == []


async def test_a_failed_live_check_refuses_the_resume(store, tmp_path):
    async def live_elsewhere(session_id):
        raise RuntimeError("claude agents did not answer")

    runner = ChatRunner(
        store,
        {"claude": Claude(FAKE_CLAUDE)},
        tmp_path,
        tmp_path / "run",
        live_elsewhere=live_elsewhere,
    )
    store.create_chat("c1", session_started=True)
    with pytest.raises(ChatError, match="cannot check .* did not answer"):
        await runner.send("c1", "hi")


async def test_stop_kills_claude_inside_a_wrapper_shell(store, tmp_path, monkeypatch):
    monkeypatch.setattr(chat_mod, "STOP_GRACE_S", 0.3)
    wrapper = [
        "sh",
        "-c",
        'exec_child() { "$@"; }; exec_child "$@"; echo after',
        "sh",
        *FAKE_CLAUDE,
    ]
    runner = ChatRunner(store, {"claude": Claude(wrapper)}, tmp_path, tmp_path / "run")
    store.create_chat("c1")
    await runner.send("c1", "DEAF")
    await until(lambda: runner.draft("c1"), "the first words")
    group = runner._live["c1"].proc.pid
    await runner.stop("c1")
    await finish(runner, "c1")
    await runner.close(keep=False)
    with pytest.raises((ProcessLookupError, PermissionError)):
        os.killpg(group, 0)


async def test_a_new_runner_attaches_to_claude_and_gets_the_answer(store, tmp_path):
    first = ChatRunner(store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run")
    store.create_chat("c1")
    await first.send("c1", "SLOWER")
    await until(lambda: first.draft("c1"), "the first words")
    pid = first._live["c1"].proc.pid
    await first.close()
    os.killpg(pid, 0)
    second = ChatRunner(store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run")
    assert await second.attach() == ["c1"]
    assert second.running("c1")
    await finish(second, "c1")
    await second.send("c1", "again")
    await finish(second, "c1")
    await second.close(keep=False)
    assert roles(store, "c1") == [
        ("user", "SLOWER"),
        ("tool", "Read /x/note.txt"),
        ("assistant", "new 1: SLOWER"),
        ("user", "again"),
        ("tool", "Read /x/note.txt"),
        ("assistant", "new 2: again"),
    ]


async def test_a_new_runner_keeps_claude_when_its_home_moved_behind_a_link(store, tmp_path):
    first = ChatRunner(store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "old" / "run")
    store.create_chat("c1")
    await first.send("c1", "SLOWER")
    await until(lambda: first.draft("c1"), "the first words")
    await first.close()
    (tmp_path / "old").rename(tmp_path / "new")
    (tmp_path / "old").symlink_to(tmp_path / "new")
    second = ChatRunner(store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "new" / "run")
    assert await second.attach() == ["c1"]
    assert second.running("c1")
    await finish(second, "c1")
    await second.close(keep=False)
    assert roles(store, "c1")[-1] == ("assistant", "new 1: SLOWER")


async def test_attach_reads_what_an_ended_claude_left_and_removes_its_folder(store, tmp_path):
    first = ChatRunner(store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run")
    store.create_chat("c1")
    await first.send("c1", "hello")
    pid = first._live["c1"].proc.pid
    await first.close()
    out = tmp_path / "run" / "c1" / "out.jsonl"
    await until(lambda: b'"type": "result"' in out.read_bytes(), "the answer in the file")
    os.killpg(pid, signal.SIGTERM)
    await until(lambda: not exists(pid), "the exit")
    second = ChatRunner(store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run")
    assert await second.attach() == ["c1"]
    await until(lambda: not second._live, "the end of the old events")
    assert roles(store, "c1")[-1] == ("assistant", "new 1: hello")
    assert store.chat("c1")["state"] == "idle"
    assert not (tmp_path / "run" / "c1").exists()


async def test_attach_never_signals_a_pid_that_now_belongs_to_another_program(store, tmp_path):
    folder = tmp_path / "run" / "c1"
    folder.mkdir(parents=True)
    (folder / "pid").write_text(str(os.getpid()))
    (folder / "out.jsonl").write_bytes(b"")
    store.create_chat("c1")
    runner = ChatRunner(store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run")
    await runner.attach()
    assert not runner._live["c1"].proc.alive
    runner._kill(runner._live["c1"])
    await until(lambda: not runner._live, "the end")
    assert not folder.exists()


async def test_a_turn_that_claude_starts_by_itself_shows_as_running(runner, store):
    states = []
    store.create_chat("c1")
    await runner.send("c1", "LATER")
    await finish(runner, "c1")
    await until(lambda: runner.running("c1"), "the turn Claude starts")
    states.append(store.chat("c1")["state"])
    await finish(runner, "c1")
    assert states == ["running"]
    assert roles(store, "c1")[-1] == ("assistant", "later: done")
    assert store.chat("c1")["state"] == "idle"


async def test_a_subagent_report_does_not_take_the_place_of_a_user_message(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "REPORT")
    await until(lambda: runner.running("c1"), "the turn")
    await runner.send("c1", "hello")
    await finish(runner, "c1")
    assert roles(store, "c1") == [
        ("user", "REPORT"),
        ("tool", "Read /x/note.txt"),
        (
            "user",
            'Another Claude session sent a message:\n<agent-message from="a1">ok</agent-message>',
        ),
        ("user", "hello"),
        ("assistant", "new 1: REPORT + hello"),
    ]


async def test_a_scheduled_prompt_is_kept_apart_from_the_persons_words(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "WAKE")
    await finish(runner, "c1")
    assert roles(store, "c1")[2] == (
        "user",
        '<agent-prompt source="scheduled">\nCheck the build.\n</agent-prompt>',
    )


async def test_an_idle_chat_with_a_background_task_runs_until_the_task_ends(store, tmp_path):
    runner = ChatRunner(
        store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run", idle_s=0.1
    )
    store.create_chat("c1")
    await runner.send("c1", "BGTASK")
    await finish(runner, "c1")
    assert runner.tasks("c1") == [
        {"kind": "Agent", "name": "Narrow the diff", "doing": "Running Show the diff"}
    ]
    await asyncio.sleep(0.4)
    assert "c1" in runner._live
    await until(lambda: not runner.tasks("c1"), "the task end")
    await until(lambda: not runner._live, "the idle exit after the task")
    await runner.close(keep=False)


async def test_a_chat_with_a_scheduled_prompt_stays_up_and_is_not_evicted(
    store, tmp_path, monkeypatch
):
    monkeypatch.setattr(chat_mod, "MAX_LIVE", 1)
    runner = ChatRunner(
        store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run", idle_s=0.1
    )
    store.create_chat("c1")
    store.create_chat("c2")
    await runner.send("c1", "CRON")
    await finish(runner, "c1")
    await asyncio.sleep(0.4)
    assert "c1" in runner._live
    with pytest.raises(ChatError, match="background work"):
        await runner.send("c2", "hi")
    await runner.close(keep=False)


async def test_a_new_runner_keeps_the_scheduled_prompt_it_finds(store, tmp_path):
    first = ChatRunner(store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run")
    store.create_chat("c1")
    await first.send("c1", "CRON")
    await finish(first, "c1")
    await first.close()
    second = ChatRunner(
        store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run", idle_s=0.1
    )
    await second.attach()
    await asyncio.sleep(0.4)
    assert "c1" in second._live
    await second.close(keep=False)


@pytest.mark.parametrize("last", ["UNCRON", "CRON ONCE"])
async def test_a_chat_frees_its_place_when_its_scheduled_prompt_is_over(
    store, tmp_path, monkeypatch, last
):
    monkeypatch.setattr(chat_mod, "MAX_LIVE", 1)
    monkeypatch.setattr(chat_mod, "JOB_GRACE_S", 0.0)
    runner = ChatRunner(store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run")
    store.create_chat("c1")
    store.create_chat("c2")
    for text in ("CRON", last):
        await runner.send("c1", text)
        await finish(runner, "c1")
    await asyncio.sleep(0.6)
    await runner.send("c2", "hi")
    await finish(runner, "c2")
    assert roles(store, "c2")[-1] == ("assistant", "new 1: hi")
    await runner.close(keep=False)


@pytest.mark.parametrize(("texts", "stays"), [(["CRON"], True), (["CRON", "UNCRON"], False)])
async def test_a_saved_mark_without_job_ids_is_checked_against_the_events(
    store, tmp_path, texts, stays
):
    first = ChatRunner(store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run")
    store.create_chat("c1")
    for text in texts:
        await first.send("c1", text)
        await finish(first, "c1")
    await first.close()
    path = tmp_path / "run" / "c1" / "state.json"
    state = json.loads(path.read_text())
    del state["jobs"]
    path.write_text(json.dumps({**state, "scheduled": True}))
    second = ChatRunner(
        store, {"claude": Claude(FAKE_CLAUDE)}, tmp_path, tmp_path / "run", idle_s=0.1
    )
    await second.attach()
    await asyncio.sleep(1.0)
    assert ("c1" in second._live) is stays
    await second.close(keep=False)


async def test_a_background_subagent_step_is_not_the_chats_turn(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "SUBAGENT")
    await finish(runner, "c1")
    await asyncio.sleep(0.6)
    assert not runner.running("c1")
    assert store.chat("c1")["state"] == "idle"
    assert runner.draft("c1") == ""
    await runner.send("c1", "hello")
    await finish(runner, "c1")
    assert roles(store, "c1") == [
        ("user", "SUBAGENT"),
        ("tool", "Read /x/note.txt"),
        ("assistant", "new 1: SUBAGENT"),
        ("user", "hello"),
        ("tool", "Read /x/note.txt"),
        ("assistant", "new 2: hello"),
    ]


class AgentPicksTheId(claude.Claude):
    """Claude, but the agent names the session itself, as Codex does."""

    def __init__(self):
        super().__init__(FAKE_CLAUDE)
        self.sessions = []

    def launch(self, session_id, resume, fork_from):
        self.sessions.append((session_id, resume))
        return super().launch(session_id, resume, fork_from)

    def parse(self, line):
        return [Started("agent-7") if isinstance(e, Started) else e for e in super().parse(line)]


async def test_an_agent_that_names_its_session_is_resumed_by_that_name(store, tmp_path):
    harness = AgentPicksTheId()
    runner = ChatRunner(store, {"claude": harness}, tmp_path, tmp_path / "run", idle_s=0.1)
    store.create_chat("c1")
    await runner.send("c1", "hi")
    await finish(runner, "c1")
    assert store.chat("c1")["session_id"] == "agent-7"
    await until(lambda: not runner.owns("c1"), "the idle end")
    await runner.send("c1", "again")
    await finish(runner, "c1")
    await runner.close(keep=False)
    assert harness.sessions == [("c1", False), ("agent-7", True)]


async def test_a_chat_for_an_agent_this_server_lacks_is_refused(runner, store):
    store.create_chat("c1", harness="codex")
    with pytest.raises(ChatError, match="cannot run codex chats"):
        await runner.send("c1", "hi")


async def test_a_process_that_the_runner_cannot_hold_is_killed(runner, store, monkeypatch):
    started = []

    def broken(pid, child=None):
        started.append(pid)
        raise AttributeError("module 'os' has no attribute 'pidfd_open'")

    monkeypatch.setattr(chat_mod, "_Process", broken)
    store.create_chat("c1")
    with pytest.raises(AttributeError):
        await runner.send("c1", "hello")
    assert len(started) == 1

    def gone():
        try:
            os.killpg(started[0], 0)
        except ProcessLookupError, PermissionError:
            return True
        return False

    await until(gone, "the end of the process group")


async def test_the_agent_names_a_chat_after_its_first_turn(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "fix the nightly export\nit failed twice")
    await finish(runner, "c1")
    await until(lambda: store.chat("c1")["title"] != "fix the nightly export", "the name")
    assert store.chat("c1")["title"] == "Named: fix the nightly expo"
    store.set_chat_title("c1", "my own name")
    await runner.send("c1", "again")
    await finish(runner, "c1")
    await asyncio.sleep(0.3)
    assert store.chat("c1")["title"] == "my own name"


async def test_a_chat_with_a_title_from_elsewhere_keeps_it(runner, store):
    store.create_chat("c1", title="Moved from the terminal")
    await runner.send("c1", "hello")
    await finish(runner, "c1")
    await asyncio.sleep(0.3)
    assert store.chat("c1")["title"] == "Moved from the terminal"


async def test_an_empty_name_keeps_the_first_line(runner, store):
    store.create_chat("c1")
    await runner.send("c1", "NONAME please")
    await finish(runner, "c1")
    await asyncio.sleep(0.3)
    assert store.chat("c1")["title"] == "NONAME please"


def test_the_name_request_matches_the_stream_json_protocol():
    assert json.loads(claude.title_line("title-1", "fix it")) == {
        "type": "control_request",
        "request_id": "title-1",
        "request": {"subtype": "generate_session_title", "description": "fix it", "persist": True},
    }
