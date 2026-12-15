# Pewch

A local web page where you chat with your coding agents, Claude Code and Codex, from a laptop or a
phone. It also holds one table of every open task. Each project is a plugin. An extension adds
what belongs to one company or tool: links for its ids, and the state of its code reviews. Pewch
only reads from outside systems.

## Run

```sh
uv run pewch
```

Pewch keeps everything in one folder, its home: `~/.pewch`, or `$PEWCH_HOME`. Only
your user can open it.

| In the home | What it is |
|---|---|
| `config.toml` | Your defaults for the options below. A key is an option name without the dashes. An option on the command line wins. |
| `pewch.db`, `pewch.log` | The database and the log. |
| `pewch.sock` | The Unix socket the server listens on. |
| `plugins/` | Your projects and extensions. See "Add a project". The core holds none of its own. |
| `hosts/` | Sockets that other hosts forward here. See "Other hosts". |
| `uploads/`, `run/` | Files attached to chats, and one folder for each running Claude. |

```toml
# ~/.pewch/config.toml
chat-cwd = "~/src"
interval = 600
```

The page uses three fonts: Merriweather for answers, Instrument Sans for the rest and JetBrains
Mono for code. They stay out of git. Download them once, or the page uses system fonts:

```sh
uv run python -m pewch.web.fonts
```

Chats start `claude` directly. Log in once with `claude` in a terminal on the host, and
chats use that login. Claude reads its settings from `~/.claude/settings.json`, not from shell
functions or aliases. To use a cloud provider instead, put its variables in the `env` block
there; for Bedrock that is `"CLAUDE_CODE_USE_BEDROCK": "1"`, `AWS_PROFILE` and `AWS_REGION`.
Without a login every chat answers "Not logged in". `--claude-command` starts Claude another
way, for example through a wrapper script.

A chat can also run Codex, when `codex` is on the host: pick it next to "New chat". Pewch
runs `codex app-server` and passes no provider settings, so Codex uses its own login and
`~/.codex/config.toml`. Log in once with `codex login`, or set `model_provider` there for a
cloud provider such as Bedrock. When the default model does not exist on your provider, set
`model` there, or start pewch with `--codex-command "codex -c model=NAME"`. Codex writes
in the chat folder only and asks for no approvals: an action that needs one is refused. A Codex
chat shows no background-task panel.

Warnings and errors, such as a failed chat turn, also go to `pewch.log` next to the
database (`--log-file` sets another path). The file leaves out the request log.

Pewch starts each chat in its own process group and stops the whole group, so a
wrapper shell cannot leave Claude running. Claude is not tied to pewch by a pipe: it reads
a named pipe and writes its events to a file, in a private folder per chat under `run/` next to
the database. The folder goes when the process ends.

A stop, restart or `--reload` of the server leaves every Claude process running, with its
background tasks. On start, the server finds each folder, checks that its process id still runs
Claude from that folder, and reads the events from where the last server stopped. A message
that waits in the queue during a restart is lost, because only the server holds it.

The server listens on the Unix socket `~/.pewch/pewch.sock`. Its folder is open to your
user only, so no other account on the desktop can reach pewch. That matters because a
chat runs Claude as you. To open it from a laptop, forward a local port to the socket and open
<http://localhost:8765>:

```sh
ssh -L 8765:/home/<user>/.pewch/pewch.sock <host>
```

ssh needs the full path on the desktop. `--port` adds TCP on 127.0.0.1,
which every local account can reach; use it only on a desktop that no one else uses.

| Option | Default | Meaning |
|---|---|---|
| `--socket` | `~/.pewch/pewch.sock` | Unix socket. Pewch makes its folder private. |
| `--port` | off | Also listen on this port on 127.0.0.1. Every local account can reach it. |
| `--db` | `~/.pewch/pewch.db` | SQLite file. The log, uploads and run folders go next to it. |
| `--interval` | `300` | Seconds between syncs. "Refresh now" starts one at once. |
| `--chat-cwd` | `~` | Folder where chat sessions run. |
| `--claude-command` | `claude` | Command that starts Claude Code. |
| `--codex-command` | `codex` | Command that starts Codex. Chats add `app-server`. |
| `--hosts` | `~/.pewch/hosts` | Folder where other hosts forward their pewch socket. |
| `--name` | none | The name of this host on the page. Without one, its chats show under "Chats here". |
| `--origin` | none | Also accept writes from pages at this https origin, such as a Tailscale Serve URL. Repeat it for more than one. |
| `--reload` | off | Restart the server when a file in `pewch/` changes. Open pages reload by themselves. A file with a syntax error does not restart it, so the running server stays up. |

### Other hosts

One pewch server that stays on is the hub. Each other host runs its own server, with its own
database and chats, and forwards its socket into the hub's `--hosts` folder over ssh. The hub
opens no port and needs no list of hosts: a host shows up when its socket does. A request to
`/h/<name>/api/...` on the hub goes on to that host's `/api/...`, and `/api/hosts` lists the
hosts whose forward is up. On each host, keep the forward open with autossh:

```sh
AUTOSSH_GATETIME=0 autossh -M 0 -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 \
  -R /home/<user>/.pewch/hosts/<name>.sock:/home/<user>/.pewch/pewch.sock <hub>
```

The first path is on the hub, the second on the host. `<name>` holds lowercase letters, digits and
`-`. When a forward ends, ssh leaves its socket on the hub, and a new forward to that path
fails. The hub removes a socket that nothing listens on within 5 seconds, so autossh gets
through on a later try. The page shows only this host.

## How it works

```mermaid
flowchart LR
  S[Sessions, scripts] -- POST /api/import --> DB[(SQLite)]
  P[Plugin collect] --> DB
  Y[Sync loop] -- read-only tools --> M[MCP server] --> C[Review system]
  Y --> DB
  DB -- version event --> UI[Web page]
```

- An extension names its MCP servers and the read-only tools of each. The sync loop starts
  a server on the first call. The client refuses every other tool name, so a plugin cannot
  call a tool that writes. Pewch reads no credential file.
- Each change to the store bumps a version number. The page holds an event stream open and
  reloads the table when the version changes.
- A review that is merged or discarded is not read again. The review of a done task is read
  once.
- When a read fails, the row keeps the last good state and shows the error under it.

## Add tasks

Send rows to the import endpoint. `GET /api/format` gives the full format.

```sh
curl -s --unix-socket ~/.pewch/pewch.sock http://localhost/api/import \
  -H "Content-Type: application/json" -d '{
  "project": "ops",
  "tasks": [{
    "id": "retry-limit",
    "name": "Retries stop after five tries",
    "description": "The worker gives up on a job after five failed tries.",
    "status": "in_review",
    "priority": "high",
    "reviews": ["PR-12"],
    "next_action": "Merge the review",
    "owner": "me",
    "decision": "Five tries, or ten?",
    "blocked_by": [],
    "parent": "",
    "links": {"explainer": "explainers/retry-limit.html"}
  }]
}'
```

- An import adds or updates rows by `(project, id)`. It removes nothing. Set `status` to
  `done` to hide a row.
- One bad row rejects the whole import. The reply lists each error with its index.
- `status` is one of `todo`, `in_progress`, `in_review`, `blocked`, `deploying`, `done`.
- A non-empty `decision` puts the row in "Waiting on you".
- `links.explainer` is a path inside the project's docs folder, or an https URL.

## Docs

`/docs` lists every doc in each project's docs folder: the files changed most recently, a
folder tree, and search over titles, paths and text. A Markdown file opens as a formatted page;
add `?raw=1` for the source. An HTML explainer opens as it is, in a sandbox.

Pewch serves only `.html`, `.md`, `.txt`, `.css` and `.svg` files. It refuses files in a
`scratch/` or hidden folder and every data file, such as `.json` or `.png`, even by a direct URL.

## Chat

`/chat` holds chats with Claude Code on this desktop. Each chat is one Claude session, run
by one long-lived process (`claude -p --input-format stream-json`) in `--chat-cwd`, which is
`~` by default. Each message goes to that process, and the page shows the answer word
by word. A finished answer shows its Markdown formatting. A message sent while Claude works waits
at the bottom of the chat. Pewch gives it to Claude when Claude starts its next tool, or
when the turn ends, and it moves into the chat when Claude reads it. Until pewch gives
it to Claude, Up in an empty box takes it back for editing, and Esc or "Cancel queued" takes
back every waiting message. With no message waiting, Esc and Stop stop Claude. When the turn shows no answer and no tool call yet, Claude also forgets the message, and the message goes back into the box for editing. Claude Code ends every background task and agent of the chat with the turn, so Stop asks first when one runs. Stop interrupts the answer and keeps the process. A process with no message for 15 minutes ends, and the next message resumes the
session (`--resume`). A process with a background task, a background agent or a scheduled
prompt does not end, because those run only inside it. At most 4 processes run at a time. A new
chat ends the oldest idle process with no such work. When there is none, the chat refuses to start.

The folder at the top right is where Claude works. Click it to pick another folder for a chat
that has no message yet. A started session stays in its folder, because Claude finds a session
only in the folder where it began. A new chat works in the folder of the chat that was open
last.

The bin icon on a chat in the sidebar removes the chat, its messages and its attached files, and ends its Claude process
with any background work. Claude keeps its own session file, so the session still shows under
"Sessions on this desktop".

A file attached to a message goes to `uploads/<chat>/` next to the database, open to your user
only, at most 20 MB each. The message ends with one `Attached file: <path>` line for each file,
and Claude reads the file from that path. Pewch never deletes these files.

A chat runs Claude with your normal settings, tools and MCP servers, in auto mode
(`--permission-mode auto --permission-prompts none`). Nobody sees a permission prompt, so an
action that needs your approval is refused, and the chat shows it as "Blocked: <tool> <command>".

A box under the last message lists the background tasks and agents that run in the chat now,
with the step each one runs. The chat list shows how many run. A background agent's own tool
calls stay out of the chat, and they do not make the chat busy, so a message goes to Claude at
once while an agent works.

"Notify me when Claude finishes" asks the browser for permission to notify. Then the page
shows a notice when a chat's turn ends and you are not looking at that chat: the tab is hidden,
or another chat is open. A turn that ends with an error or a blocked action says "Claude needs
you". A click on the notice opens the chat. The page must be open, and the browser treats only
`https` and `localhost` pages as safe for notices, so open the page through the ssh tunnel.

A chat loads its newest 150 messages. Scrolling to the top, or "Load older messages", loads
the 150 before them. After that, the page asks the server only for messages newer than the last
one it shows, and adds them below the drawn ones. Back at the bottom, a chat that holds more
than 300 loaded messages keeps only the newest 150.

The sidebar also lists, folded by default, the Claude Code sessions on this desktop: the live ones from
`claude agents --json`, then the most recent transcripts under `~/.claude/projects`.

- **Continue** moves an ended session here. The chat shows the last 200 messages of the
  transcript and runs Claude in the session's folder with `--resume`.
- **Branch** copies a session into a new chat (`--resume <id> --fork-session`). The original
  session does not change, so Branch also works for a session that is open in a terminal.

Only one process may drive a session. Pewch refuses Continue, and refuses to start a
process for a hosted chat, while `claude agents` lists that session in another process. When
`claude agents` fails, pewch refuses too. A hosted session shows in `claude agents` while
its process runs, so a terminal can see it is in use.

The page inserts each answer as HTML. The server builds that HTML with a tag allowlist: raw
HTML in an answer shows as text, a link keeps only an `http`, `https` or `mailto` target, and
an image shows as its alt text. The chat page also sends a Content-Security-Policy that blocks
inline scripts.

## Add a project

Make a package folder in `~/.pewch/plugins/`, or keep it in its own repository and link it
there. Add one file per project. The core finds each module at start-up. A module whose name
starts with `_` holds helpers, and the core does not load it. A folder in `plugins/` that is not
a package stops the start, so a plugin is never left out in silence.

```sh
mkdir -p ~/.pewch/plugins && ln -s ~/my-plugins/my_plugins ~/.pewch/plugins/
```

```python
# ~/.pewch/plugins/my_plugins/ops.py
from pewch.plugins import Plugin

PLUGIN = Plugin(name="ops", label="Ops")
```

Set `docs_root` to a folder to list the project's docs on the Docs page.

To let the project find rows by itself, subclass `Plugin` and override `collect`. It gets a
context with `call_tool` for the read-only tools that the extensions list, and returns rows in
the import format.

## Add an extension

A module sets `EXTENSION` to an `Extension` for what belongs to a company or a tool:

| Field | Gives |
|---|---|
| `text_links` | Ids in chat text that become links, such as `PR-12`. |
| `id_links` | Task link kinds whose value can be an id, which pewch makes a URL. |
| `review_sources` | Each one builds a review source from the tool context. A source names its id pattern, its URL and how it reads the state of a review. |
| `mcp_servers` | The MCP servers behind the tool context, each with its read-only tools. |

## Check a change

```sh
uv run ruff format --check . && uv run ruff check . && uv run pytest
```

`tests/browser` drives the chat page in headless Chromium against the real server and the
fake Claude. They skip when the browser is missing; install it once with
`uv run playwright install chromium-headless-shell`. `PEWCH_SHOTS=<folder>` saves a
screenshot of each test's last state, and `PEWCH_SCHEME=dark` shows the dark theme.
