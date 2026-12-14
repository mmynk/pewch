"""Code review state. An extension supplies each review source: the form of its ids, the URL
of a review, and how to read its state."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any, Protocol


class ReviewError(Exception):
    """The source could not read a review."""


@dataclass(frozen=True)
class ReviewState:
    review_id: str
    source: str
    """The name the page shows, for example "Gerrit" in "Gerrit says merged"."""
    label: str
    """open, approved, merged, discarded, or the source's own word."""
    final: bool
    """True when the review can change no more, so a sync can skip it."""
    summary: str = ""
    details: tuple[str, ...] = ()
    """Short facts the page shows after the label, such as "rev 3" or "2 approvals"."""

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["details"] = list(self.details)
        return data

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> ReviewState | None:
        """None for a stored state in another shape; the next sync reads it again."""
        try:
            return cls(
                review_id=str(data["review_id"]),
                source=str(data["source"]),
                label=str(data["label"]),
                final=bool(data["final"]),
                summary=str(data.get("summary", "")),
                details=tuple(str(d) for d in data.get("details", ())),
            )
        except (KeyError, TypeError):
            return None


class ReviewSource(Protocol):
    name: str
    pattern: re.Pattern[str]
    """Matches a whole review id of this source."""
    url: str
    """Holds `{review_id}`."""
    example: str

    async def fetch(self, review_id: str) -> ReviewState: ...


class Reviews:
    def __init__(self, sources: Sequence[ReviewSource] = ()):
        self.sources = tuple(sources)

    def source(self, review_id: str) -> ReviewSource | None:
        return next((s for s in self.sources if s.pattern.fullmatch(review_id)), None)

    def url(self, review_id: str) -> str | None:
        source = self.source(review_id)
        return source.url.format(review_id=review_id) if source else None

    async def fetch(self, review_id: str) -> ReviewState:
        source = self.source(review_id)
        if source is None:
            raise ReviewError(f"{review_id}: no review source reads this id")
        return await source.fetch(review_id)
