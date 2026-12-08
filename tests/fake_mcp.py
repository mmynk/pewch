"""Stand-in MCP server for tests. Speaks JSON-RPC on stdio like docs-mcp.

Tool `Echo` returns its arguments. Tool `Fail` returns a tool error. Tool `Exit` makes the
process exit. The first line of stderr-free output proves the client sent --include-tools.
"""

import json
import sys

allowed = []
if "--include-tools" in sys.argv:
    allowed = sys.argv[sys.argv.index("--include-tools") + 1].split(",")


def reply(message_id, result=None, error=None):
    body = {"jsonrpc": "2.0", "id": message_id}
    if error is not None:
        body["error"] = error
    else:
        body["result"] = result
    sys.stdout.write(json.dumps(body) + "\n")
    sys.stdout.flush()


def text(payload, is_error=False):
    return {"content": [{"type": "text", "text": json.dumps(payload)}], "isError": is_error}


for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    if "id" not in message:
        continue
    if method == "initialize":
        sys.stdout.write("not json, a log line\n")
        reply(message["id"], {"protocolVersion": "2024-11-05", "capabilities": {}})
    elif method == "tools/call":
        name = message["params"]["name"]
        args = message["params"]["arguments"]
        if name not in allowed:
            reply(message["id"], error={"code": -32603, "message": f"Unknown tool: {name}"})
        elif name == "Echo":
            reply(message["id"], text({"args": args, "allowed": allowed}))
        elif name == "Fail":
            reply(message["id"], text({"content": {"status": "error", "error": "boom"}}, True))
        elif name == "Exit":
            sys.exit(3)
    else:
        reply(message["id"], error={"code": -32601, "message": "no such method"})
