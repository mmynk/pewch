"""Stand-in for `claude -p --output-format stream-json`. The prompt on stdin picks the case.

Every reply names the session flag it got, so a test can see --session-id or --resume.
"FAIL" ends with an error result, "CRASH" exits 2 with no result, "SLOW" waits to be stopped.
"""

import json
import sys
import time

argv = sys.argv[1:]
prompt = sys.stdin.read()
mode = "resume" if "--resume" in argv else "new"
session = argv[argv.index("--resume" if mode == "resume" else "--session-id") + 1]


def emit(event):
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


if prompt == "CRASH":
    sys.stderr.write("first line\nfatal: no credentials\n")
    sys.exit(2)
emit(
    {
        "type": "system",
        "subtype": "init",
        "session_id": session,
        "tools": argv[argv.index("--tools") + 1],
    }
)
if prompt == "SLOW":
    time.sleep(30)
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
emit({"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "..."}]}})
emit({"type": "assistant", "message": {"content": [{"type": "text", "text": f"{mode}: {prompt}"}]}})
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
    emit({"type": "result", "subtype": "success", "is_error": False, "result": f"{mode}: {prompt}"})
