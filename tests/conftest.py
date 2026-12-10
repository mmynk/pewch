import re
import sys
from pathlib import Path

import pytest

from tracker.codereview import CrState
from tracker.model import IdLink, set_id_links
from tracker.store import Store

FAKE_CLAUDE = [sys.executable, "-I", str(Path(__file__).with_name("fake_claude.py"))]


def review_state(review_id="PR-1", status="PENDING", merged=False, approved=False, **kw):
    return CrState(
        review_id=review_id,
        status=status,
        merged=merged,
        revision=kw.get("revision", 1),
        summary=kw.get("summary", "[Pkg] change"),
        approved=approved,
        approvers=tuple(kw.get("approvers", ())),
        failed_checks=tuple(kw.get("failed_checks", ())),
        open_critical_comments=kw.get("open_critical_comments", 0),
        updated_at=kw.get("updated_at", 0),
    )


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
