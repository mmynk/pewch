"""The events that the chat runner reads from a coding agent, whatever its own protocol. Each
harness module turns one line of its agent's output into these."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Started:
    """The agent keeps the session now, so a later process resumes it."""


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
    """One tool call, as "Name detail". Schedules is true for a tool that starts work later."""

    line: str
    schedules: bool = False


@dataclass(frozen=True)
class Echo:
    """A user message that the agent read. External is true for a message that the agent got
    from somewhere other than this runner, such as a finished background task; its text then
    goes into the chat. Ref names the message for a later rewind."""

    ref: str
    text: str = ""
    external: bool = False


@dataclass(frozen=True)
class Rewound:
    request_id: str
    ok: bool
    prefill: str = ""
    detail: str = ""


@dataclass(frozen=True)
class TurnEnded:
    """Error is empty for a turn that ended well. Blocked holds one line per refused action."""

    error: str = ""
    blocked: list[str] = field(default_factory=list)


Event = (
    Started | Busy | Tasks | Progress | Delta | Answer | Notice | Tool | Echo | Rewound | TurnEnded
)
