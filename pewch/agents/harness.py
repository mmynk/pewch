"""The events that the chat runner reads from a coding agent, whatever its own protocol. Each
harness module turns one line of its agent's output into these."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class Started:
    """The agent keeps the session now, so a later process resumes it. Session_id is set when
    the agent picks the id; an agent that takes the id from the runner leaves it empty."""

    session_id: str = ""


@dataclass(frozen=True)
class Busy:
    """The agent works on a turn. A turn that the agent starts by itself, such as after a
    background task ends, begins with this."""


@dataclass(frozen=True)
class Tasks:
    """The background tasks and agents that run now, by id. Each value has kind and name."""

    tasks: dict[str, dict[str, str]]


@dataclass(frozen=True)
class Progress:
    task_id: str
    doing: str


@dataclass(frozen=True)
class Delta:
    """More text of the answer that the agent writes now."""

    text: str


@dataclass(frozen=True)
class Answer:
    text: str


@dataclass(frozen=True)
class Notice:
    """A message from the agent program itself, such as a login failure. The hint, when set,
    tells the user how to fix it."""

    text: str
    hint: str = ""


@dataclass(frozen=True)
class Tool:
    """One tool call, as "Name detail"."""

    line: str


@dataclass(frozen=True)
class Scheduled:
    """The agent will start a turn by itself later. Until is the Unix time after which the job
    starts no more turns: its only run, or its expiry. None is a job without an end."""

    job_id: str
    until: float | None


@dataclass(frozen=True)
class Unscheduled:
    job_id: str


@dataclass(frozen=True)
class Echo:
    """A user message that the agent read. External is true for a message that the agent got
    from somewhere other than this runner, such as a finished background task; its text then
    goes into the chat, and source names its origin as the agent reports it, such as
    "scheduled". Ref names the message for a later rewind."""

    ref: str
    text: str = ""
    external: bool = False
    source: str = ""


@dataclass(frozen=True)
class Rewound:
    request_id: str
    ok: bool
    prefill: str = ""
    detail: str = ""


@dataclass(frozen=True)
class Titled:
    """The agent named the session."""

    title: str


@dataclass(frozen=True)
class TurnEnded:
    """Error is empty for a turn that ended well. Blocked holds one line per refused action."""

    error: str = ""
    blocked: list[str] = field(default_factory=list)


Event = (
    Started
    | Busy
    | Tasks
    | Progress
    | Delta
    | Answer
    | Notice
    | Tool
    | Scheduled
    | Unscheduled
    | Echo
    | Rewound
    | Titled
    | TurnEnded
)


class Harness(Protocol):
    """One coding agent's protocol. The runner starts `launch(...)` behind a named pipe and an
    event file, writes the lines that these methods give, and reads events through parse."""

    label: str
    """The agent's name in messages, for example "Claude"."""
    command: list[str]
    """The agent's own command. The runner checks that its program exists before a launch."""

    name: str
    """The key that a chat stores, for example "claude"."""

    def launch(self, session_id: str, resume: bool, fork_from: str | None) -> list[str]:
        """The whole command line for one process, which can put a bridge in front of the
        agent."""

    def user(self, text: str) -> bytes: ...

    def interrupt(self, request_id: str) -> bytes: ...

    def rewind(self, request_id: str, ref: str) -> bytes | None:
        """The request to forget the user message that ref names, and all after it. None when
        the agent cannot do that, so a stop never takes a message back."""

    def title(self, request_id: str, description: str) -> bytes | None:
        """The request to name the session from a description of it. None when the agent
        cannot name a session, so the chat keeps the first line of its first message."""

    def parse(self, line: bytes) -> list[Event]: ...

    def draft_only(self, line: bytes) -> bool:
        """True for a line that changes only the answer so far, which a new runner rebuilds,
        so the runner need not save its place after it."""
