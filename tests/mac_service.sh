#!/bin/sh
# Installs the real LaunchAgent with the fake Claude, and checks that a chat outlives a restart.
# It writes to ~/.pewch and ~/Library/LaunchAgents, so run it only on a machine made for tests.
set -eu
[ -n "${CI:-}" ] || { echo "run this only in CI"; exit 1; }
trap 'cat "$HOME/.pewch/launchd.log" "$HOME/.pewch/pewch.log" || true' EXIT

url=http://localhost:8765
target=gui/$(id -u)/io.github.mmynk.pewch
post() { curl -sSf -H 'Content-Type: application/json' -d "$2" "$url$1"; }
server() { launchctl print "$target" | awk '$1 == "pid" { print $3 }'; }
wait_for() {
  for _ in $(seq 60); do
    if "$@" >/dev/null 2>&1; then return; fi
    sleep 0.5
  done
  echo "timed out: $*"
  return 1
}
answers() { curl -sSf "$url/api/chats/$chat" | grep -q "new $1: "; }

python=$(uv run python -c 'import sys; print(sys.executable)')
uv run pewch service install --claude-command "$python -I $PWD/tests/fake_claude.py"
grep -qx 'port = 8765' "$HOME/.pewch/config.toml"
wait_for curl -sSf "$url/api/chats"

chat=$(post /api/chats '{}' | sed 's/.*"id": "\([^"]*\)".*/\1/')
post "/api/chats/$chat/messages" '{"text": "hello"}'
wait_for answers 1
agent=$(cat "$HOME/.pewch/run/$chat/pid")
old=$(server)

launchctl kickstart -k "$target"
wait_for curl -sSf "$url/api/chats"
[ "$(server)" != "$old" ]
kill -0 "$agent"
post "/api/chats/$chat/messages" '{"text": "again"}'
wait_for answers 2
[ "$(cat "$HOME/.pewch/run/$chat/pid")" = "$agent" ]

uv run pewch service install --claude-command "$python -I $PWD/tests/fake_claude.py"
wait_for curl -sSf "$url/api/chats"
kill -0 "$agent"

uv run pewch service uninstall
if launchctl print "$target" >/dev/null 2>&1; then echo "still loaded"; exit 1; fi
kill -0 "$agent"
kill -- "-$agent"
echo "the service works"
