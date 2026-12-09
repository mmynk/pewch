"""Markdown to HTML that a page can insert as is. Raw HTML in the source shows as text.

The parser follows CommonMark with GitHub tables and strikethrough, because Claude writes
that dialect: a list can start right after a line of text, and a nested list uses two spaces.
"""

from __future__ import annotations

import functools
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml
from markdown_it.token import Token

LINK_SCHEMES = frozenset({"http", "https", "mailto"})


def _safe_href(href: str) -> bool:
    href = href.strip()
    parts = urlsplit(href)
    if parts.scheme:
        return parts.scheme.lower() in LINK_SCHEMES
    return not href.startswith("//")


def _link_open(renderer: Any, tokens: Sequence[Token], idx: int, options: Any, env: Any) -> str:
    tokens[idx].attrSet("target", "_blank")
    tokens[idx].attrSet("rel", "noopener noreferrer")
    return renderer.renderToken(tokens, idx, options, env)


def _image(renderer: Any, tokens: Sequence[Token], idx: int, options: Any, env: Any) -> str:
    """An image shows as its alt text, so no page loads a remote file."""
    alt = renderer.renderInlineAsText(tokens[idx].children or [], options, env)
    return f"<span>{escapeHtml(alt)}</span>"


def _converter() -> MarkdownIt:
    md = MarkdownIt(
        "commonmark", {"html": False, "breaks": True, "linkify": False, "xhtmlOut": False}
    )
    md.enable(["table", "strikethrough"])
    md.validateLink = _safe_href
    md.add_render_rule("link_open", _link_open)
    md.add_render_rule("image", _image)
    return md


_MD = _converter()


@functools.lru_cache(maxsize=4096)
def safe_html(source: str) -> str:
    return _MD.render(source).strip()
