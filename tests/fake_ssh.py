"""Stands in for `ssh -N -L LOCAL:REMOTE NAME`: listens on LOCAL until SIGTERM. It appends its
arguments to ssh.log next to LOCAL's folder. When a file `drop` is in that folder, it exits 255."""

import os
import signal
import socket
import sys
import time
from pathlib import Path

args = sys.argv[1:]
local = Path(args[args.index("-L") + 1].split(":", 1)[0])
root = local.parent.parent
with open(root / "ssh.log", "a") as log:
    log.write(" ".join(args) + "\n")
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
if (root / "drop").exists():
    print("ssh: connect to host: Connection refused", file=sys.stderr)
    sys.exit(255)
local.unlink(missing_ok=True)
server = socket.socket(socket.AF_UNIX)
server.bind(str(local))
server.listen()
while not (root / "drop").exists():
    time.sleep(0.05)
print("Connection closed by remote host", file=sys.stderr)
os._exit(255)
