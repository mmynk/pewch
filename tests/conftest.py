import pytest

from tracker.codereview import CrState
from tracker.store import Store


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
