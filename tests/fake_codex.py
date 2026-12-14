"""Stand-in for `codex app-server`: JSON-RPC lines on stdio. Each message picks the case.

Threads live in .fake-codex.json in the working folder, so a new process resumes them. Each
answer is "turn N: TEXT", where N counts the thread's turns, so a test sees what Codex kept.
"SLOW" streams until an interrupt arrives. "HUSH" shows nothing until an interrupt arrives.
"TOOL" runs a shell command, then answers 0.6 seconds later with every message of the turn.
"NOMODEL" fails as a missing model does on a cloud provider.
"""

import json
import sys
import threading
import time
from pathlib import Path

STORE = Path(".fake-codex.json")
lock = threading.Lock()
threads = json.loads(STORE.read_text()) if STORE.exists() else {}
state = {"thread": "", "turn": "", "texts": [], "interrupted": threading.Event()}
counter = [0]


def save():
    STORE.write_text(json.dumps(threads))


def emit(message):
    with lock:
        sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
        sys.stdout.flush()


def note(method, **params):
    emit({"method": method, "params": {"threadId": state["thread"], **params}})


def new_id(prefix):
    counter[0] += 1
    return f"{prefix}-{counter[0]}"


def user_item(text):
    item = {"type": "userMessage", "id": new_id("u"), "content": [{"type": "text", "text": text}]}
    note("item/started", turnId=state["turn"], item=item)
    note("item/completed", turnId=state["turn"], item=item)


def end(status, error=None):
    turn = {"id": state["turn"], "status": status, "error": error, "items": []}
    if status in ("completed", "interrupted"):
        threads[state["thread"]].append(state["turn"])
        save()
    state["turn"] = ""
    note("turn/completed", turn=turn)


def answer(text):
    item = {"type": "agentMessage", "id": new_id("m"), "text": text, "phase": "final_answer"}
    note("item/started", turnId=state["turn"], item=item)
    note("item/agentMessage/delta", turnId=state["turn"], itemId=item["id"], delta=text)
    note("item/completed", turnId=state["turn"], item=item)


def run_turn(text):
    number = len(threads[state["thread"]]) + 1
    if "NOMODEL" in text:
        error = {
            "message": "unexpected status 404 Not Found: The model 'x' does not exist",
            "codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 404}},
        }
        note("error", turnId=state["turn"], error=error, willRetry=False)
        end("failed", error)
    elif "SLOW" in text or "HUSH" in text:
        if "SLOW" in text:
            note("item/agentMessage/delta", turnId=state["turn"], itemId="m-slow", delta="count")
        state["interrupted"].wait(20)
        end("interrupted")
    elif "TOOL" in text:
        item = {"type": "commandExecution", "id": new_id("c"), "command": "/bin/zsh -lc 'ls -a'"}
        note("item/started", turnId=state["turn"], item=item)
        time.sleep(0.6)
        note("item/completed", turnId=state["turn"], item=item)
        answer(f"turn {number}: " + " + ".join(state["texts"]))
        end("completed")
    else:
        answer(f"turn {number}: {text}")
        end("completed")


def turn_start(params):
    text = params["input"][0]["text"]
    if state["turn"]:
        state["texts"].append(text)
        user_item(text)
        return {"turn": {"id": state["turn"], "status": "inProgress"}}
    state["turn"], state["texts"] = new_id("turn"), [text]
    state["interrupted"].clear()
    note("turn/started", turn={"id": state["turn"], "status": "inProgress"})
    user_item(text)
    threading.Thread(target=run_turn, args=(text,), daemon=True).start()
    return {"turn": {"id": state["turn"], "status": "inProgress"}}


def handle(method, params):
    if method == "initialize":
        return {"userAgent": "fake"}
    if method == "thread/start":
        state["thread"] = new_id(f"thread{len(threads)}")
        threads[state["thread"]] = []
        save()
        return {"thread": {"id": state["thread"]}}
    if method == "thread/resume":
        if params["threadId"] not in threads:
            raise KeyError(f"no rollout found for thread id {params['threadId']}")
        state["thread"] = params["threadId"]
        return {"thread": {"id": state["thread"]}}
    if method == "turn/start":
        return turn_start(params)
    if method == "turn/interrupt":
        state["interrupted"].set()
        return {}
    if method == "thread/revert":
        turns = threads[state["thread"]]
        before = params["beforeTurnId"]
        if before in turns:
            del turns[turns.index(before) :]
        save()
        return {"thread": {"id": state["thread"]}}
    raise KeyError(f"unknown method {method}")


for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    try:
        emit({"id": message["id"], "result": handle(message["method"], message.get("params", {}))})
    except KeyError as err:
        emit({"id": message["id"], "error": {"code": -32600, "message": err.args[0]}})
