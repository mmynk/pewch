"""Helpers that tests import: the fake Claude, a fake review source and the whole app."""

import os
import re
import subprocess
import sys
from pathlib import Path

from pewch.agents.claude import Claude
from pewch.agents.codex import Codex
from pewch.agents.sessions import Sessions
from pewch.chat.runner import ChatRunner
from pewch.chat.uploads import Uploads
from pewch.plugins import Plugin
from pewch.reviews import Reviews, ReviewState
from pewch.tasks.sync import Syncer
from pewch.web.app import create_app


def exists(pid):
    """True for a process that runs or waits for its parent to read its exit code."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def child_pids(pid):
    found = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True)
    return [int(line) for line in found.stdout.split()]


FAKE_CLAUDE = [sys.executable, "-I", str(Path(__file__).with_name("fake_claude.py"))]
FAKE_CODEX = [sys.executable, "-I", str(Path(__file__).with_name("fake_codex.py"))]


FINAL = ("merged", "discarded")


def review(review_id="PR-1", label="open", **kw):
    return ReviewState(
        id=review_id,
        source="Example",
        label=label,
        final=label in FINAL,
        summary=kw.get("summary", "[Pkg] change"),
        details=tuple(kw.get("details", ("rev 1",))),
    )


class FakeSource:
    name = "Example"
    pattern = re.compile(r"PR-\d+")
    url = "https://reviews.example.dev/{id}"
    example = "PR-1"

    def __init__(self, fetch):
        self._fetch = fetch

    async def fetch(self, review_id):
        return await self._fetch(review_id)


def make_app(store, tmp_path, docs_root=None, hosts=None, origins=(), tailscale_users=(), owner=""):
    """The whole web app with the fake Claude, a fake review source and one project, "demo".
    Returns the app and its chat runner, which the caller closes."""

    async def fetch(review_id):
        return review(review_id)

    async def tailscale_owner():
        return owner

    plugins = {"demo": Plugin(name="demo", label="Demo", docs_root=docs_root)}
    syncer = Syncer(store, plugins, Reviews([FakeSource(fetch)]), ctx=None, interval=3600)
    sessions = Sessions(tmp_path / "projects", FAKE_CLAUDE, cache_s=0)
    chat = ChatRunner(
        store,
        {"claude": Claude(FAKE_CLAUDE), "codex": Codex(FAKE_CODEX)},
        tmp_path,
        tmp_path / "run",
        live_elsewhere=sessions.is_live,
    )
    uploads = Uploads(tmp_path / "uploads")
    app = create_app(
        store,
        plugins,
        syncer,
        chat,
        sessions,
        uploads,
        hosts,
        origins,
        fonts=tmp_path / "fonts",
        tailscale_users=tailscale_users,
        tailscale_owner=tailscale_owner,
    )
    return app, chat
