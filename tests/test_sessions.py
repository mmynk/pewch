import json

import pytest
from support import FAKE_CLAUDE

from pewch.agents import sessions as sessions_mod
from pewch.agents.sessions import LiveListError, Sessions, history, subtitle, summarize, title

S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
S3 = "33333333-3333-4333-8333-333333333333"


def write(path, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e, separators=(",", ":")) + "\n" for e in entries))


def user(text, **kw):
    return {"type": "user", "cwd": "/w/proj", "message": {"role": "user", "content": text}, **kw}


def assistant(*blocks, **kw):
    return {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}, **kw}


ENTRIES = [
    {"type": "mode", "sessionId": S1},
    user("Plan the <system-reminder>secret hint</system-reminder>alpha work"),
    assistant({"type": "thinking", "thinking": "hidden"}),
    assistant({"type": "tool_use", "name": "Read", "input": {"file_path": "/w/proj/a.md"}}),
    user([{"type": "tool_result", "tool_use_id": "t1", "content": "file body"}]),
    assistant({"type": "text", "text": "Here is the **plan**."}),
    user("meta text", isMeta=True),
    assistant({"type": "text", "text": "subagent text"}, isSidechain=True),
    user("Summary of the earlier turns", isCompactSummary=True),
    {"type": "ai-title", "aiTitle": "Alpha beta work", "sessionId": S1},
    user([{"type": "text", "text": "And the tests?"}]),
    {
        "type": "assistant",
        "message": {"model": "<synthetic>", "content": [{"type": "text", "text": "Not logged in"}]},
    },
]


@pytest.fixture
def projects(tmp_path):
    root = tmp_path / "projects"
    write(root / "-w-proj" / f"{S1}.jsonl", ENTRIES)
    write(root / "-w-other" / f"{S2}.jsonl", [user("hi", cwd="/w/other")])
    write(root / "-w-other" / "not-a-session.jsonl", [user("x")])
    write(root / "-w-none" / f"{S3}.jsonl", [{"type": "mode"}])
    return root


def test_history_keeps_the_main_thread_text_and_tool_calls(projects):
    assert history(projects / "-w-proj" / f"{S1}.jsonl") == [
        ("user", "Plan the alpha work"),
        ("tool", "Read /w/proj/a.md"),
        ("assistant", "Here is the **plan**."),
        ("user", "And the tests?"),
        ("error", "Not logged in"),
    ]


def test_history_keeps_only_the_last_messages(projects):
    assert history(projects / "-w-proj" / f"{S1}.jsonl", limit=1) == [("error", "Not logged in")]


def test_summary_reads_the_folder_and_titles(projects):
    summary = summarize(projects / "-w-proj" / f"{S1}.jsonl")
    assert summary.cwd == "/w/proj"
    assert summary.titles["ai-title"] == "Alpha beta work"
    assert summary.titles["first-prompt"] == "Plan the alpha work"
    assert summarize(projects / "-w-none" / f"{S3}.jsonl") is None


def test_summary_of_a_large_file_reads_the_head_and_the_tail(tmp_path, monkeypatch):
    monkeypatch.setattr(sessions_mod, "HEAD_BYTES", 200)
    monkeypatch.setattr(sessions_mod, "TAIL_BYTES", 200)
    path = tmp_path / f"{S1}.jsonl"
    filler = [{"type": "attachment", "pad": "x" * 100}] * 20
    write(path, [user("first"), *filler, {"type": "custom-title", "customTitle": "named"}])
    summary = summarize(path)
    assert (summary.cwd, summary.titles["custom-title"]) == ("/w/proj", "named")


async def test_list_puts_live_sessions_first_and_names_them(projects, monkeypatch):
    agents = [{"sessionId": S2, "name": "other-1", "status": "busy", "cwd": "/w/other"}]
    monkeypatch.setenv("FAKE_CLAUDE_AGENTS", json.dumps(agents))
    listed, error = await Sessions(projects, FAKE_CLAUDE).list()
    assert error is None
    assert [(s.id, s.title, s.subtitle, s.live, s.status, s.cwd) for s in listed] == [
        (S2, "other-1", "", True, "busy", "/w/other"),
        (S1, "Alpha beta work", "", False, "ended", "/w/proj"),
    ]


@pytest.mark.parametrize(
    ("titles", "live_name", "shown", "below"),
    [
        ({"ai-title": "Alpha work", "first-prompt": "hi"}, "demo-2", "demo-2", "Alpha work"),
        ({"custom-title": "beta", "ai-title": "Alpha work"}, "demo-2", "beta", "Alpha work"),
        ({"ai-title": "Alpha work", "first-prompt": "hi"}, None, "Alpha work", ""),
        ({"first-prompt": "hi\nmore"}, None, "hi", ""),
        ({}, None, "Session 11111111", ""),
    ],
)
def test_title_prefers_the_rename_then_the_process_name(titles, live_name, shown, below):
    assert title(titles, S1, live_name) == shown
    assert subtitle(titles, shown) == below


async def test_a_live_session_with_no_transcript_is_listed(projects, monkeypatch):
    new = "44444444-4444-4444-8444-444444444444"
    agents = [{"sessionId": new, "name": "fresh", "cwd": "/w/x", "startedAt": 0}]
    monkeypatch.setenv("FAKE_CLAUDE_AGENTS", json.dumps(agents))
    listed, _ = await Sessions(projects, FAKE_CLAUDE).list()
    assert listed[0].id == new
    assert listed[0].live


async def test_a_failed_live_list_still_lists_transcripts(projects, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_AGENTS", "not json")
    sessions = Sessions(projects, FAKE_CLAUDE)
    listed, error = await sessions.list()
    assert error == "claude agents did not return JSON"
    assert {s.id for s in listed} == {S1, S2}
    with pytest.raises(LiveListError):
        await sessions.is_live(S1)


async def test_a_live_check_failure_exit_is_an_error(projects, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_AGENTS_EXIT", "1")
    with pytest.raises(LiveListError, match="exit 1"):
        await Sessions(projects, FAKE_CLAUDE).is_live(S1)


async def test_is_live_does_not_use_the_cache(projects, monkeypatch):
    sessions = Sessions(projects, FAKE_CLAUDE, cache_s=3600)
    assert not await sessions.is_live(S1)
    monkeypatch.setenv("FAKE_CLAUDE_AGENTS", json.dumps([{"sessionId": S1}]))
    assert await sessions.is_live(S1)


@pytest.mark.parametrize(
    "bad", ["../x", "*", "AAAAAAAA-1111-4111-8111-111111111111", f"{S1}/../{S2}"]
)
def test_transcript_accepts_only_a_session_id(projects, bad):
    sessions = Sessions(projects, FAKE_CLAUDE)
    assert sessions.transcript(bad) is None
    assert sessions.transcript(S1) == projects / "-w-proj" / f"{S1}.jsonl"
