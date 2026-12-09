from tracker.message_parts import user_parts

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
        {"kind": "text", "html": "<p>see &lt;b&gt;this&lt;/b&gt;</p>"}
    ]
