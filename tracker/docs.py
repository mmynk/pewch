"""Index, search and Markdown rendering for a project's docs folder."""

from __future__ import annotations

import html
import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import markdown

LISTED = frozenset({".html", ".htm", ".md", ".markdown", ".txt"})
SERVED = LISTED | {".css", ".svg"}
MARKDOWN = frozenset({".md", ".markdown"})
PRIVATE_DIR = "scratch"
MAX_TEXT = 200_000
SNIPPET = 80

_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_H1 = re.compile(r"<h1[^>]*>(.*?)</h1>", re.I | re.S)
_DROP = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.I | re.S)
_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


def is_public(rel: PurePosixPath) -> bool:
    """A file the tracker may serve: a known doc type, outside scratch and hidden folders.

    The docs folder keeps private data in `scratch/` folders and in data files, so those
    stay unreachable even by a direct URL.
    """
    if any(part.startswith(".") or part == PRIVATE_DIR for part in rel.parts):
        return False
    return rel.suffix.lower() in SERVED


@dataclass(frozen=True)
class Doc:
    path: str
    title: str
    mtime: float
    size: int
    text: str


class DocIndex:
    """Re-reads only the files whose size or mtime changed since the last call."""

    def __init__(self, root: Path):
        self.root = root
        self._docs: dict[str, Doc] = {}

    def docs(self) -> list[Doc]:
        seen: dict[str, Doc] = {}
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if d != PRIVATE_DIR and not d.startswith("."))
            for name in filenames:
                full = Path(dirpath) / name
                rel = PurePosixPath(full.relative_to(self.root).as_posix())
                if rel.suffix.lower() not in LISTED or not is_public(rel):
                    continue
                try:
                    stat = full.stat()
                except OSError:
                    continue
                key = str(rel)
                cached = self._docs.get(key)
                if cached and cached.mtime == stat.st_mtime and cached.size == stat.st_size:
                    seen[key] = cached
                    continue
                seen[key] = _read(full, key, stat.st_mtime, stat.st_size)
        self._docs = seen
        return sorted(seen.values(), key=lambda d: d.path)

    def search(self, query: str, limit: int = 50) -> list[tuple[Doc, str]]:
        terms = [t for t in query.lower().split() if t]
        if not terms:
            return []
        scored = []
        for doc in self.docs():
            title, path, text = doc.title.lower(), doc.path.lower(), doc.text.lower()
            if not all(t in title or t in path or t in text for t in terms):
                continue
            score = sum(
                5 * title.count(t) + 2 * path.count(t) + min(text.count(t), 20) for t in terms
            )
            scored.append((score, doc.mtime, doc, _snippet(doc.text, text, terms)))
        scored.sort(key=lambda item: (-item[0], -item[1]))
        return [(doc, snippet) for _, _, doc, snippet in scored[:limit]]


def _read(full: Path, rel: str, mtime: float, size: int) -> Doc:
    raw = full.read_text(encoding="utf-8", errors="replace")[: MAX_TEXT * 2]
    if full.suffix.lower() in (".html", ".htm"):
        title = _first(_TITLE, raw) or _first(_H1, raw)
        text = _plain(_DROP.sub(" ", raw))
    else:
        title = next((line[2:].strip() for line in raw.splitlines() if line.startswith("# ")), "")
        text = _SPACE.sub(" ", raw).strip()
    if not title:
        title = PurePosixPath(rel).stem.replace("-", " ").replace("_", " ")
    return Doc(path=rel, title=title[:200], mtime=mtime, size=size, text=text[:MAX_TEXT])


def _first(pattern: re.Pattern[str], raw: str) -> str:
    match = pattern.search(raw)
    return _plain(match.group(1)) if match else ""


def _plain(fragment: str) -> str:
    return _SPACE.sub(" ", html.unescape(_TAG.sub(" ", fragment))).strip()


def _snippet(text: str, lowered: str, terms: list[str]) -> str:
    hits = [i for i in (lowered.find(t) for t in terms) if i >= 0]
    if not hits:
        return text[: 2 * SNIPPET]
    start = max(0, min(hits) - SNIPPET)
    end = min(len(text), start + 2 * SNIPPET)
    return ("..." if start else "") + text[start:end] + ("..." if end < len(text) else "")


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="/static/doc.css">
</head><body><nav><a href="/docs">Docs</a> / {crumbs} &middot; <a href="?raw=1">Source</a></nav>
<main>{body}</main></body></html>
"""


def render_markdown(source: str, rel: str) -> str:
    body = markdown.markdown(
        source, extensions=["tables", "fenced_code", "sane_lists", "toc"], output_format="html"
    )
    title = next((line[2:].strip() for line in source.splitlines() if line.startswith("# ")), rel)
    return PAGE.format(title=html.escape(title), crumbs=html.escape(rel), body=body)
