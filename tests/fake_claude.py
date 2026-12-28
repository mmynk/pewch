"""Stand-in for a long-lived `claude -p --input-format stream-json`. Each message picks the case.

Each reply names the session mode and the turn number, so a test sees which process answered.
`agents --json` prints FAKE_CLAUDE_AGENTS. "WHERE" answers with the working folder.
"FAIL" ends with an error result. "NOLOGIN" sends Claude Code's own login notice.
"CRASH" exits 2 with no result. "SLOW" streams until an interrupt arrives.
"DEAF" streams and ignores the interrupt. "WAIT" starts a second tool after 0.6 seconds, reads one
more message within 2 seconds, and answers both in the same turn.
"SLOWER" streams its answer slowly. "DENY" reports one refused Bash call in its result.
"LATER" answers, then starts a turn by itself 0.5 seconds later, as after a background task.
"REPORT" gets a subagent report during its turn, then reads one more message.
"BGTASK" reports one background task that ends 0.6 seconds after the answer.
"/model NAME" answers as a local command: no replay of the message, and no model turn.
"CRON" schedules a repeated prompt as job j1. "CRON ONCE" schedules it once, 0.5 seconds later.
"UNCRON" cancels job j1.
"SUBAGENT" answers, then its background subagent runs a tool 0.3 seconds later.
"HUSH" shows nothing until an interrupt arrives. A later rewind forgets the message, unless the
message also holds "KEEP".
After its input closes, the fake waits a little before it exits, as Claude does.
"""

import json
import os
import queue
import sys
import threading
import time

argv = sys.argv[1:]
if argv[:2] == ["agents", "--json"]:
    sys.stdout.write(os.environ.get("FAKE_CLAUDE_AGENTS", "[]"))
    sys.exit(int(os.environ.get("FAKE_CLAUDE_AGENTS_EXIT", "0")))
if "--fork-session" in argv:
    mode = "fork"
elif "--resume" in argv:
    mode = "resume"
else:
    mode = "new"
session = argv[argv.index("--resume" if mode == "resume" else "--session-id") + 1]
inbox: queue.Queue = queue.Queue()


def read_stdin():
    for line in sys.stdin:
        inbox.put(json.loads(line))
    inbox.put(None)


def emit(event):
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def delta(text):
    emit(
        {
            "type": "stream_event",
            "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}},
        }
    )


def text_block(text):
    emit({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})


said: dict[str, str] = {}


def replay(message):
    uuid = f"u{len(said) + 1}"
    said[uuid] = message["message"]["content"]
    if "--replay-user-messages" in argv:
        emit({**message, "isReplay": True, "uuid": uuid})


def wait_for_more():
    """Reads messages sent during the turn, as Claude does between tool calls."""
    taken = []
    for _ in range(40):
        try:
            message = inbox.get(timeout=0.05)
        except queue.Empty:
            continue
        if message and message.get("type") == "user":
            replay(message)
            taken.append(message["message"]["content"])
            break
    return taken


def interrupted(deaf):
    try:
        message = inbox.get(timeout=0.05)
    except queue.Empty:
        return False
    if message and message.get("type") == "control_request" and not deaf:
        emit({"type": "control_response", "response": {"request_id": message["request_id"]}})
        return True
    return False


def stream_until_interrupt(deaf, hush=False):
    for _ in range(600):
        if not hush:
            delta("tick ")
        if interrupted(deaf):
            if not hush:
                text_block("tick tick")
            emit({"type": "result", "subtype": "error_during_execution", "is_error": True})
            return


def cron(name, result):
    emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name}]}})
    content = [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "ok"}]
    message = {"role": "user", "content": content}
    emit({"type": "user", "message": message, "tool_use_result": result})


def answer(turn, prompt):
    emit({"type": "system", "subtype": "init", "session_id": session})
    if prompt == "CRASH":
        sys.stderr.write("first line\nfatal: no credentials\n")
        sys.stderr.flush()
        sys.exit(2)
    if prompt.startswith("/model "):
        time.sleep(0.3)
        name = prompt.removeprefix("/model ")
        content = [{"type": "text", "text": f"Set model to {name}"}]
        emit(
            {
                "type": "assistant",
                "message": {"model": "<synthetic>", "content": content},
                "local_command_run": {"command": "model", "args": name},
            }
        )
        emit({"type": "result", "subtype": "success", "is_error": False, "num_turns": 0})
        return
    if prompt == "NOLOGIN":
        notice = "Not logged in · Please run /login"
        emit(
            {
                "type": "assistant",
                "message": {"model": "<synthetic>", "content": [{"type": "text", "text": notice}]},
            }
        )
        emit({"type": "result", "subtype": "success", "is_error": True, "result": notice})
        return
    if prompt in ("SLOW", "DEAF") or prompt.startswith("HUSH"):
        stream_until_interrupt(deaf=prompt == "DEAF", hush=prompt.startswith("HUSH"))
        return
    emit(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "name": "Read", "input": {"file_path": "/x/note.txt"}},
                ]
            },
        }
    )
    emit({"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "."}]}})
    reply = f"{mode} {turn}: {prompt}"
    if prompt == "WAIT":
        time.sleep(0.6)
        emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Glob"}]}})
        reply = f"{mode} {turn}: WAIT + " + " + ".join(wait_for_more())
    if prompt == "BGTASK":
        task = {"task_id": "b1", "task_type": "local_agent", "description": "Narrow the diff"}
        emit({"type": "system", "subtype": "background_tasks_changed", "tasks": [task]})
        progress = {"task_id": "b1", "description": "Running Show the diff"}
        emit({"type": "system", "subtype": "task_progress", **progress})
    if prompt == "CRON":
        soon = (time.time() + 0.5) * 1000
        month = 30 * 86_400_000
        cron("CronCreate", {"id": "j1", "recurring": True, "nextFireAt": soon, "maxAgeMs": month})
    if prompt == "CRON ONCE":
        soon = (time.time() + 0.5) * 1000
        cron("CronCreate", {"id": "j1", "recurring": False, "nextFireAt": soon})
    if prompt == "UNCRON":
        cron("CronDelete", {"id": "j1"})
    if prompt == "REPORT":
        time.sleep(0.3)
        report = (
            'Another Claude session sent a message:\n<agent-message from="a1">ok</agent-message>'
        )
        emit(
            {
                "type": "user",
                "isReplay": True,
                "isSynthetic": True,
                "origin": {"kind": "peer", "handback": True},
                "message": {"role": "user", "content": report},
            }
        )
        reply = f"{mode} {turn}: REPORT + " + " + ".join(wait_for_more())
    if prompt == "WAKE":
        emit(
            {
                "type": "user",
                "isReplay": True,
                "isSynthetic": True,
                "turnOrigin": "scheduled",
                "message": {"role": "user", "content": "Check the build."},
            }
        )
    if prompt == "WHERE":
        reply = f"{mode} {turn}: {os.getcwd()}"
    for word in reply.split(" "):
        delta(word + " ")
        time.sleep(0.3 if prompt == "SLOWER" else 0.06)
    text_block(reply)
    if prompt == "FAIL":
        emit(
            {
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "result": "model error",
            }
        )
    else:
        denied = {"tool_name": "Bash", "tool_input": {"command": "git push", "description": "Push"}}
        emit(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": reply,
                "permission_denials": [denied] if prompt == "DENY" else [],
            }
        )
    if prompt == "LATER":
        threading.Timer(0.5, turn_by_itself).start()
    if prompt == "BGTASK":
        threading.Timer(0.6, tasks_end).start()
    if prompt == "SUBAGENT":
        threading.Timer(0.3, subagent_step).start()


def subagent_step():
    tool = {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}
    emit({"type": "assistant", "parent_tool_use_id": "toolu_1", "message": {"content": [tool]}})
    text = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "sub "}}
    emit({"type": "stream_event", "parent_tool_use_id": "toolu_1", "event": text})


def tasks_end():
    emit({"type": "system", "subtype": "background_tasks_changed", "tasks": []})


def turn_by_itself():
    delta("later ")
    time.sleep(0.3)
    text_block("later: done")
    emit({"type": "result", "subtype": "success", "is_error": False, "result": "later: done"})


threading.Thread(target=read_stdin, daemon=True).start()
turn = 0
while (message := inbox.get()) is not None:
    request = message.get("request") or {}
    if request.get("subtype") == "generate_session_title":
        title = (
            "Named: " + request["description"][:20]
            if "NONAME" not in request["description"]
            else ""
        )
        reply_to = {
            "subtype": "success",
            "request_id": message["request_id"],
            "response": {"title": title},
        }
        emit({"type": "control_response", "response": reply_to})
    if request.get("subtype") == "rewind_conversation":
        text = said.get(request["target_message_uuid"], "")
        rewound = bool(text) and "KEEP" not in text
        response = {"rewound": rewound, "prefillText": text if rewound else None}
        reply_to = {"subtype": "success", "request_id": message["request_id"], "response": response}
        emit({"type": "control_response", "response": reply_to})
    if message.get("type") == "user":
        turn += 1
        text = message["message"]["content"]
        if not text.startswith("/model "):
            replay(message)
        answer(turn, text)
time.sleep(0.3)
