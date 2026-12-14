"""Task rows and the validation of rows that come from imports and plugins."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

STATUSES = ("todo", "in_progress", "in_review", "blocked", "deploying", "done")
PRIORITIES = ("high", "normal", "low")
LINK_KINDS = ("explainer", "slack")
"""The link kinds of the core. An extension adds kinds whose value can be an id."""

REVIEW_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._#:/-]{0,63}$")
TASK_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,99}$")
HTTPS_URL = re.compile(r"^https://[^\s]+$")

_FIELDS = {
    "id",
    "name",
    "description",
    "status",
    "priority",
    "reviews",
    "next_action",
    "owner",
    "decision",
    "blocked_by",
    "parent",
    "links",
}
_REQUIRED = ("id", "name")


@dataclass(frozen=True)
class Task:
    id: str
    project: str
    name: str
    description: str = ""
    status: str = "todo"
    priority: str = "normal"
    reviews: tuple[str, ...] = ()
    next_action: str = ""
    owner: str = ""
    decision: str = ""
    blocked_by: tuple[str, ...] = ()
    parent: str = ""
    links: dict[str, str] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["reviews"] = list(self.reviews)
        data["blocked_by"] = list(self.blocked_by)
        return data


class InvalidTask(ValueError):
    """A row that breaks the import format. The message names the field."""


def parse_task(project: str, raw: Any) -> Task:
    if not isinstance(raw, dict):
        raise InvalidTask("a task must be a JSON object")
    unknown = sorted(set(raw) - _FIELDS)
    if unknown:
        raise InvalidTask(f"unknown field(s): {', '.join(unknown)}")
    for key in _REQUIRED:
        if not raw.get(key):
            raise InvalidTask(f"{key}: required")

    task_id = _text(raw, "id", 100)
    if not TASK_ID.match(task_id):
        raise InvalidTask(f"id: {task_id!r} must match {TASK_ID.pattern}")
    status = _choice(raw, "status", STATUSES, "todo")
    priority = _choice(raw, "priority", PRIORITIES, "normal")

    reviews = _text_list(raw, "reviews")
    for review_id in reviews:
        if not REVIEW_ID.match(review_id) or (
            _review_ids and not any(p.fullmatch(review_id) for p, _ in _review_ids)
        ):
            examples = " or ".join(e for _, e in _review_ids) or "PR-12"
            raise InvalidTask(f"reviews: {review_id!r} is not a review id like {examples}")

    parent = _text(raw, "parent", 100)
    if parent == task_id:
        raise InvalidTask("parent: a task cannot be its own parent")

    return Task(
        id=task_id,
        project=project,
        name=_text(raw, "name", 200),
        description=_text(raw, "description", 1000),
        status=status,
        priority=priority,
        reviews=tuple(dict.fromkeys(reviews)),
        next_action=_text(raw, "next_action", 300),
        owner=_text(raw, "owner", 100),
        decision=_text(raw, "decision", 500),
        blocked_by=tuple(_text_list(raw, "blocked_by")),
        parent=parent,
        links=_links(raw.get("links")),
    )


def _text(raw: dict[str, Any], key: str, limit: int) -> str:
    value = raw.get(key, "")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise InvalidTask(f"{key}: must be a string")
    value = value.strip()
    if len(value) > limit:
        raise InvalidTask(f"{key}: longer than {limit} characters")
    return value


def _choice(raw: dict[str, Any], key: str, allowed: tuple[str, ...], default: str) -> str:
    value = _text(raw, key, 40) or default
    if value not in allowed:
        raise InvalidTask(f"{key}: {value!r} is not one of {', '.join(allowed)}")
    return value


def _text_list(raw: dict[str, Any], key: str) -> list[str]:
    value = raw.get(key) or []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise InvalidTask(f"{key}: must be a list of strings")
    if len(value) > 20:
        raise InvalidTask(f"{key}: more than 20 items")
    return [v.strip() for v in value if v.strip()]


@dataclass(frozen=True)
class IdLink:
    """A link kind whose value can be an id as well as an https URL. `url` holds `{id}`."""

    kind: str
    pattern: re.Pattern[str]
    url: str
    example: str


_id_links: dict[str, IdLink] = {}
_review_ids: list[tuple[re.Pattern[str], str]] = []


def set_review_ids(ids: Sequence[tuple[re.Pattern[str], str]]) -> None:
    """The id pattern and an example id of each review source. With none, any safe id is valid."""
    _review_ids[:] = ids


def set_id_links(kinds: Sequence[IdLink]) -> None:
    _id_links.clear()
    _id_links.update({k.kind: k for k in kinds if k.kind not in LINK_KINDS})


def link_kinds() -> tuple[str, ...]:
    return (*LINK_KINDS, *_id_links)


def link_url(kind: str, value: str) -> str | None:
    """The URL for an id link, or None when the kind takes no id."""
    id_link = _id_links.get(kind)
    return id_link.url.format(id=value) if id_link else None


def _links(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise InvalidTask("links: must be an object")
    kinds = link_kinds()
    unknown = sorted(set(value) - set(kinds))
    if unknown:
        raise InvalidTask(f"links: unknown kind(s): {', '.join(unknown)}")
    links = {}
    for kind in kinds:
        link = value.get(kind)
        if not link:
            continue
        if not isinstance(link, str) or len(link) > 500:
            raise InvalidTask(f"links.{kind}: must be a string of at most 500 characters")
        link = link.strip()
        id_link = _id_links.get(kind)
        if id_link and not HTTPS_URL.match(link) and not id_link.pattern.fullmatch(link):
            raise InvalidTask(f"links.{kind}: must be an id like {id_link.example} or an https URL")
        if kind == "slack" and not HTTPS_URL.match(link):
            raise InvalidTask("links.slack: must be an https URL")
        if kind == "explainer" and not HTTPS_URL.match(link) and not _is_relative_path(link):
            raise InvalidTask(
                "links.explainer: must be an https URL or a path inside the project docs folder"
            )
        links[kind] = link
    return links


def _is_relative_path(path: str) -> bool:
    parts = path.split("/")
    return not path.startswith("/") and ".." not in parts and "\\" not in path
