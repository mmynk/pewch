import re
import sys
from pathlib import Path

import pytest

from tracker.model import IdLink, set_id_links
from tracker.reviews import ReviewState
from tracker.store import Store

FAKE_CLAUDE = [sys.executable, "-I", str(Path(__file__).with_name("fake_claude.py"))]


FINAL = ("merged", "discarded")


def review(review_id="PR-1", label="open", **kw):
    return ReviewState(
        review_id=review_id,
        source="Example",
        label=label,
        final=label in FINAL,
        summary=kw.get("summary", "[Pkg] change"),
        details=tuple(kw.get("details", ("rev 1",))),
    )


class FakeSource:
    name = "Example"
    pattern = re.compile(r"PR-\d+")
    url = "https://reviews.example.dev/{review_id}"
    example = "PR-1"

    def __init__(self, fetch):
        self._fetch = fetch

    async def fetch(self, review_id):
        return await self._fetch(review_id)


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


TICKET = IdLink("ticket", re.compile(r"T-\d+"), "https://tickets.example.dev/{id}", "T-12")


@pytest.fixture
def ticket_links():
    set_id_links([TICKET])
    yield
    set_id_links([])
