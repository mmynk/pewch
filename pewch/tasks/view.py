"""The rows the UI shows: stored tasks joined with review state, plus the notes where they
disagree."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from ..model import Task, link_url
from ..reviews import Reviews
from ..store import StoredReview, StoredTask


def drift(task: Task, reviews: dict[str, StoredReview]) -> str:
    """One line when the stored status and the review source disagree. Empty when a review
    state is missing."""
    states = [s for review_id in task.reviews if review_id in reviews and (s := reviews[review_id].state)]
    if not task.reviews or len(states) != len(task.reviews):
        return ""
    labels = [s.label for s in states]
    source = " and ".join(dict.fromkeys(s.source for s in states))
    if task.status == "done":
        still_open = [s.review_id for s in states if not s.final]
        if still_open:
            return f"Status says done. {source} says {', '.join(still_open)} is not merged."
        return ""
    if all(label == "merged" for label in labels) and task.status in (
        "todo",
        "in_progress",
        "in_review",
    ):
        return f"Status says {task.status.replace('_', ' ')}. {source} says merged."
    if all(label == "discarded" for label in labels):
        return f"{source} says discarded."
    return ""


def task_rows(
    tasks: list[StoredTask], reviews: dict[str, StoredReview], reviews: Reviews
) -> list[dict[str, Any]]:
    rows = []
    for stored in tasks:
        task = stored.task
        row = task.to_json()
        row["key"] = f"{task.project}:{task.id}"
        row["updated_at"] = stored.updated_at
        row["drift"] = drift(task, reviews)
        row["review_states"] = [_review_view(review_id, reviews.get(review_id), reviews) for review_id in task.reviews]
        row["blocked_urls"] = {b: url for b in task.blocked_by if (url := reviews.url(b))}
        row["links"] = _links(task)
        rows.append(row)
    return rows


def _review_view(review_id: str, stored: StoredReview | None, reviews: Reviews) -> dict[str, Any]:
    view: dict[str, Any] = {"review_id": review_id, "url": reviews.url(review_id)}
    if stored is None:
        return view
    if stored.state:
        view["state"] = stored.state.to_json()
        view["fetched_at"] = stored.fetched_at
    if stored.error:
        view["error"] = stored.error
        view["error_at"] = stored.error_at
    return view


def _links(task: Task) -> dict[str, str]:
    links = {}
    for kind, value in task.links.items():
        if value.startswith("https://"):
            links[kind] = value
        elif url := link_url(kind, value):
            links[kind] = url
        elif kind == "explainer":
            links[kind] = f"/docs/{task.project}/{quote(value)}"
    return links
