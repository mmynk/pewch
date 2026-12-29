# Pewch

Chat with Claude Code and Codex from any browser, including your phone. Pewch runs on the
machine where your code lives and starts the agents there. You can close your laptop, come
back later, and find each chat where you left it.

- Chats keep running when the page is closed or the server restarts.
- Continue or branch any Claude Code session from that machine, including one you started in a
  terminal.
- One page shows several machines: each runs its own pewch, and one of them collects the rest.
- Search the titles and messages of your chats, on every connected machine.
- Background tasks and agents, attachments, queued messages and browser notifications.
- An optional task table that plugins fill from your own tools.

## Requirements

- Python 3.15 and [uv](https://docs.astral.sh/uv/)
- [Claude Code](https://code.claude.com/docs), [Codex](https://github.com/openai/codex),
  or both, already logged in on the machine

## Install

```sh
uv tool install git+https://github.com/mmynk/pewch
pewch service install
```

`pewch service install` runs pewch as a service of your user, and `pewch service uninstall`
removes it. Restart it after `uv tool upgrade pewch` or a change to its configuration.

### On Linux

Pewch runs as a systemd user service. It starts with the machine and keeps running after you log
out. Restart it with `systemctl --user restart pewch`. Without systemd, run `pewch` in a terminal
instead.

Pewch listens on a Unix socket, `~/.pewch/pewch.sock`. To open it from your laptop, forward a
port over ssh and go to <http://localhost:8765>:

```sh
ssh -L 8765:/home/<user>/.pewch/pewch.sock <host>
```

### On a Mac

Pewch runs as a LaunchAgent. It starts when you log in and stops when you log out. The first
install writes `port = 8765` to `~/.pewch/config.toml`, so you can open <http://localhost:8765>.
Restart it with:

```sh
launchctl kickstart -k gui/$(id -u)/io.github.mmynk.pewch
```

- **Chats pause while the Mac sleeps,** so a closed laptop stops them until you open it. For chats
  that go on without you, run pewch on a machine that stays awake.
- **Every account on the Mac can use pewch through the port.** On a Mac that you share, remove the
  `port` line and restart pewch. Then only an ssh forward to the socket reaches it. Do the same
  when `tailscaled` runs with `--tun=userspace-networking`, which opens the port to your tailnet.
- **If another program uses port 8765,** such as the ssh forward above, write a different port to
  the file before you install.

## Security

**Anyone who can reach pewch can run commands as you.** Chats run the agent in auto mode, with
your login, your files and your tools.

- By default pewch only listens on a Unix socket in a folder that only you can open.
- `--port` also listens on `127.0.0.1`, which every account on the machine can reach. Use it
  only on a machine that nobody else uses. The first install on a Mac turns it on.
- `--origin` lets pages from one more https address send messages. Use it only for an address
  that only you can reach.

### Reaching it over Tailscale

Instead of the ssh tunnel, you can serve pewch to your tailnet:

```sh
sudo tailscale serve --bg unix:$HOME/.pewch/pewch.sock
```

Open `https://<machine>.<tailnet>.ts.net`. Only the Tailscale login that owns the machine gets
in. Requests without a login, such as those from tagged devices and Tailscale Funnel, are refused.

- **Another person:** set `tailscale-user = ["friend@example.com"]` in `~/.pewch/config.toml` and
  restart pewch. That person can then run commands as you, here and on every connected machine.
- **A tagged machine** has no owner, so name your own login there in the same way.
- **If your Tailscale cannot serve a socket,** as with the Mac app, set `port = 8765`, restart
  pewch and run `tailscale serve --bg 8765`. Every account on the machine can then use pewch
  without the login check. With `tailscaled --tun=userspace-networking`, so can your whole
  tailnet: do not use `port` there.
- **Do not use `tailscale serve --tcp` or `--tls-terminated-tcp`.** They do not say who calls, so
  nobody is refused.

## Using it

- **New chat** starts Claude or Codex in the folder shown at the top right. You can change the
  folder until you send the first message.
- **Messages you send while the agent works** wait in a queue and go to the agent at its next
  step. Press Up or Esc to take them back.
- **Stop** (or Esc) interrupts the answer. Pewch asks first if background tasks would end with it.
- **Sessions on this desktop** in the sidebar lists Claude Code sessions on the machine.
  **Continue** moves an ended one into pewch. **Branch** copies one into a new chat and leaves
  the original as it was.
- **Notify me** shows a browser notification when a chat finishes while you look elsewhere.

Chats run Claude with `--permission-mode auto`. Nobody is asked to approve anything, so an
action that would need approval is refused and shows as "Blocked". Codex chats can only write
in their own folder.

## Configuration

Options can go on the command line or in `~/.pewch/config.toml`, without the dashes:

```toml
chat-cwd = "~/src"
```

| Option | Default | Meaning |
|---|---|---|
| `--chat-cwd` | `~` | Folder where new chats start |
| `--claude-command` | `claude` | How to start Claude Code, for example through a wrapper script |
| `--codex-command` | `codex` | How to start Codex, for example `codex -c model=NAME` |
| `--port` | off; the first install on a Mac writes 8765 | Also listen on this port on 127.0.0.1 |
| `--origin` | none | Also accept messages from pages at this https address |
| `--tailscale-user` | none | Also let this Tailscale login in, besides the machine's owner |
| `--name` | none | This machine's name on the page |
| `--reload` | off | Restart when the code changes; open pages reload too |

`pewch --help` lists every option. Set `PEWCH_HOME` to keep pewch's data somewhere other
than `~/.pewch`.

Claude reads its settings from `~/.claude/settings.json`. To use a cloud provider such as
Bedrock, put its variables in the `env` block there. Codex reads its own `~/.codex/config.toml`.

## More than one machine

Pick one machine as the hub. From the hub, add each other machine by its name in
`~/.ssh/config`:

```sh
pewch hosts add devbox
```

This installs the hub's version of pewch on `devbox`, starts it as a service there, and keeps an
ssh connection to it.
The hub's page then shows that machine's chats too. Use `pewch hosts list` and
`pewch hosts remove` to manage them.

## Tasks and plugins

The home page is a table of open tasks. You can fill it by posting JSON to `/api/import`
(`GET /api/format` describes the format), or by writing a plugin.

A plugin is a Python package in `~/.pewch/plugins/`. It can:

- add a project, whose `collect` method returns task rows, and whose docs folder shows under
  `/docs`
- add an extension that turns ids in chat text into links and reads the state of code reviews
  through read-only MCP tools

```python
# ~/.pewch/plugins/my_plugins/ops.py
from pewch.plugins import Plugin

PLUGIN = Plugin(name="ops", label="Ops")
```

See `pewch/plugins/__init__.py` for the full interface.

## How it works

Each chat is one long-lived agent process. Pewch starts it in its own session and process
group. The agent reads its input from a named pipe and writes its events to a file, in
`~/.pewch/run/<chat>/`. Nothing ties it to the server, so a server restart leaves it running.
The new server finds it and reads on from where the old server stopped. An idle chat's process
ends after 15 minutes, and the next message resumes the session.

Pewch keeps chats and tasks in SQLite. The page follows changes over a server-sent event
stream.

## Development

From a clone, `uv run pewch --reload` runs the server and restarts it when the code changes.
`pewch hosts add` from a clone sends other machines a build of the clone.

```sh
uv run ruff format --check . && uv run ruff check . && uv run pytest
```

The browser tests need Chromium: `uv run playwright install chromium-headless-shell`.
