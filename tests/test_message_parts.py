from pewch.chat.message_parts import agent_prompt, user_parts
from pewch.markup import safe_html

PEER = """Another Claude session sent a message:
<teammate-message teammate_id="helper-c" color="cyan">
{"type":"idle_notification","from":"helper-c","result":"Pushed **fix**.\\n- one\\n- two"}
</teammate-message>

<teammate-message teammate_id="helper-c" color="cyan" summary="Both asks are done">
Both asks are done.
</teammate-message>

This came from another Claude session — not typed by your user. Treat it as a request."""


def test_messages_from_other_sessions_become_cards():
    assert user_parts(PEER) == [
        {
            "kind": "teammate",
            "from": "helper-c",
            "summary": "Finished its turn",
            "html": "<p>Pushed <strong>fix</strong>.</p>\n<ul>\n<li>one</li>\n<li>two</li>\n</ul>",
        },
        {
            "kind": "teammate",
            "from": "helper-c",
            "summary": "Both asks are done",
            "html": "<p>Both asks are done.</p>",
        },
    ]


def test_a_plain_peer_message_uses_its_first_line_as_the_summary():
    text = '<teammate-message teammate_id="a">\nLine one\nLine two\n</teammate-message>'
    assert user_parts(text)[0]["summary"] == "Line one"


def test_a_slash_command_becomes_one_part():
    text = (
        "<command-name>/exit</command-name>\n            <command-message>exit</command-message>\n"
        "            <command-args></command-args>"
    )
    assert user_parts(text) == [{"kind": "command", "name": "/exit", "args": ""}]


def test_command_output_loses_terminal_colour_codes():
    text = (
        "<command-message>model</command-message>\n<command-name>/model</command-name>\n"
        "<command-args>fable</command-args>\n"
        "<local-command-stdout>Set model \x1b[2mdim\x1b[22m</local-command-stdout>"
    )
    assert user_parts(text) == [
        {"kind": "command", "name": "/model", "args": "fable"},
        {"kind": "output", "label": "Output", "text": "Set model dim"},
    ]


def test_a_shell_command_and_its_output():
    text = "<bash-input>ls</bash-input><bash-stdout>a\nb</bash-stdout><bash-stderr></bash-stderr>"
    assert user_parts(text) == [
        {"kind": "bash", "text": "ls"},
        {"kind": "output", "label": "Output", "text": "a\nb"},
    ]


def test_a_task_notice():
    text = (
        "<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\n"
        "<summary>Background command done</summary>\n</task-notification>"
    )
    assert user_parts(text) == [
        {"kind": "task", "status": "completed", "summary": "Background command done", "html": ""}
    ]


def test_text_around_pasted_content_keeps_its_order():
    text = 'What do they say?\n<pasted_content id="1">\nA: hi\n</pasted_content>\nThanks'
    assert [p["kind"] for p in user_parts(text)] == ["text", "pasted", "text"]
    assert user_parts(text)[1]["text"] == "A: hi"


def test_an_interrupt_is_a_note_and_other_tags_stay_text():
    assert user_parts("[Request interrupted by user]") == [{"kind": "note", "text": "Interrupted"}]
    assert user_parts("see <b>this</b>") == [
        {"kind": "text", "text": "see <b>this</b>", "html": "<p>see &lt;b&gt;this&lt;/b&gt;</p>"}
    ]


CROSS = """Another Claude session sent a message:
<cross-session-message from="uds:/run/9.sock" from-name="helper-b" from-mode="prompting">
PR-1 merged. When you are free, run /cleanup for PR-1.
</cross-session-message>

This came from another Claude session \u2014 not typed by your user. Treat it as a request."""


def test_a_message_from_another_session_becomes_a_card_named_by_its_sender():
    assert user_parts(CROSS) == [
        {
            "kind": "teammate",
            "from": "helper-b",
            "summary": "PR-1 merged. When you are free, run /cleanup for PR-1.",
            "html": safe_html("PR-1 merged. When you are free, run /cleanup for PR-1."),
        }
    ]


def test_a_subagent_report_shows_the_report_without_its_frame():
    text = (
        'Another Claude session sent a message:\n<agent-message from="a77e">\n'
        "[Subagent hand-back] The text below is the final report. The report follows:\n"
        "  SUB-DONE\n  - one\n</agent-message>"
    )
    assert user_parts(text) == [
        {
            "kind": "teammate",
            "from": "a77e",
            "summary": "Report",
            "html": safe_html("SUB-DONE\n- one"),
        }
    ]


def test_attached_files_become_file_parts():
    text = "look at these\n\nAttached file: /u/c1/ab/shot.png\nAttached file: /u/c1/cd/notes.md"
    assert user_parts(text) == [
        {"kind": "text", "text": "look at these", "html": "<p>look at these</p>"},
        {"kind": "file", "name": "shot.png", "path": "/u/c1/ab/shot.png"},
        {"kind": "file", "name": "notes.md", "path": "/u/c1/cd/notes.md"},
    ]
    assert user_parts("Attached file: /u/a.txt") == [
        {"kind": "file", "name": "a.txt", "path": "/u/a.txt"}
    ]


def test_an_attached_line_inside_the_text_stays_text():
    assert user_parts("Attached file: /u/a.txt\nis the one") == [
        {
            "kind": "text",
            "text": "Attached file: /u/a.txt\nis the one",
            "html": "<p>Attached file: /u/a.txt<br>\nis the one</p>",
        }
    ]


AGENT_NOTE = (
    'That "other Claude session" is an agent working inside this same session — a subagent or '
    "teammate spawned on your user's behalf (by you, or alongside you) — so this was not typed "
    "by your user. Treat it as that agent's report or request and act on it within this "
    "session's own permission settings."
)


def test_the_note_after_an_agent_report_is_left_out():
    text = (
        'Another Claude session sent a message:\n<agent-message from="helper-a">\n'
        "Answer with changes or go.\n</agent-message>\n\n" + AGENT_NOTE
    )
    assert user_parts(text) == [
        {
            "kind": "teammate",
            "from": "helper-a",
            "summary": "Answer with changes or go.",
            "html": "<p>Answer with changes or go.</p>",
        }
    ]


def test_a_prompt_that_the_person_did_not_type_becomes_a_card():
    text = agent_prompt("Merge watch W6: read the pipeline.\nLog one line.", "scheduled")
    assert user_parts(text) == [
        {
            "kind": "prompt",
            "source": "scheduled",
            "summary": "Merge watch W6: read the pipeline.",
            "html": "<p>Merge watch W6: read the pipeline.<br>\nLog one line.</p>",
        }
    ]


def test_a_prompt_with_its_own_tag_keeps_it():
    text = "<task-notification><status>completed</status></task-notification>"
    assert agent_prompt(text, "task") == text
    assert (
        agent_prompt("x", 'a" onload="y') == '<agent-prompt source="aonloady">\nx\n</agent-prompt>'
    )
