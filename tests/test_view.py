import pytest
from conftest import FakeSource, review

from tracker.model import parse_task
from tracker.reviews import Reviews
from tracker.store import StoredReview
from tracker.view import drift, task_rows


def reviews(*states):
    return {s.review_id: StoredReview(s, "2026-12-07T00:00:00+00:00", None, None) for s in states}


@pytest.mark.parametrize(
    ("status", "states", "expected"),
    [
        (
            "in_review",
            [review("PR-1", "merged")],
            "Status says in review. Example says merged.",
        ),
        ("in_review", [review("PR-1", "merged"), review("PR-2")], ""),
        ("done", [review("PR-1")], "Status says done. Example says PR-1 is not merged."),
        ("done", [review("PR-1", "merged")], ""),
        ("in_review", [review("PR-1", "approved")], ""),
        ("blocked", [review("PR-1", "discarded")], "Example says discarded."),
        ("deploying", [review("PR-1", "merged")], ""),
    ],
)
def test_drift(status, states, expected):
    task = parse_task(
        "demo", {"id": "a", "name": "A", "status": status, "reviews": [s.review_id for s in states]}
    )
    assert drift(task, reviews(*states)) == expected


def test_drift_is_empty_until_every_review_is_synced():
    task = parse_task("demo", {"id": "a", "name": "A", "status": "done", "reviews": ["PR-1", "PR-2"]})
    assert drift(task, reviews(review("PR-1"))) == ""


def test_row_links_and_review_view(store, ticket_links):
    task = parse_task(
        "demo",
        {
            "id": "a",
            "name": "A",
            "reviews": ["PR-7", "PR-3"],
            "links": {
                "explainer": "explainers/two words.html",
                "ticket": "T-123456",
                "slack": "https://example.slack.com/archives/C1/p1",
            },
        },
    )
    store.upsert_tasks([task])
    store.set_review_error("PR-7", "boom")
    (row,) = task_rows(store.tasks(), store.review_states(), Reviews([FakeSource(None)]))
    assert row["key"] == "demo:a"
    assert row["links"] == {
        "explainer": "/docs/demo/explainers/two%20words.html",
        "ticket": "https://tickets.example.dev/T-123456",
        "slack": "https://example.slack.com/archives/C1/p1",
    }
    assert row["review_states"] == [
        {
            "review_id": "PR-7",
            "url": "https://reviews.example.dev/PR-7",
            "error": "boom",
            "error_at": row["review_states"][0]["error_at"],
        },
        {"review_id": "PR-3", "url": None},
    ]
