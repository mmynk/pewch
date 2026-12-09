"""Markdown to HTML that a page can insert as is. Raw HTML in the source shows as text.

The parser follows CommonMark with GitHub tables and strikethrough, because Claude writes
that dialect: a list can start right after a line of text, and a nested list uses two spaces.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml
from markdown_it.rules_core import StateCore
from markdown_it.token import Token

from .model import REVIEW_URL

REVIEW_IN_TEXT = re.compile(r"\bCR-\d{1,12}\b")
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


def _review_link(review_id: str, inner: Token) -> list[Token]:
    return [
        Token("link_open", "a", 1, attrs={"href": REVIEW_URL.format(review_id=review_id)}),
        inner,
        Token("link_close", "a", -1),
    ]


def _split_reviews(text: str) -> list[Token]:
    tokens, start = [], 0
    for match in REVIEW_IN_TEXT.finditer(text):
        if match.start() > start:
            tokens.append(Token("text", "", 0, content=text[start : match.start()]))
        tokens += _review_link(match.group(), Token("text", "", 0, content=match.group()))
        start = match.end()
    if start < len(text):
        tokens.append(Token("text", "", 0, content=text[start:]))
    return tokens


def _review_links(state: StateCore) -> None:
    """Links each review id outside a link, also one written as plain text or as code."""
    for block in state.tokens:
        if block.type != "inline" or not block.children:
            continue
        children, depth = [], 0
        for token in block.children:
            depth += {"link_open": 1, "link_close": -1}.get(token.type, 0)
            if depth == 0 and token.type == "text" and REVIEW_IN_TEXT.search(token.content):
                children += _split_reviews(token.content)
            elif depth == 0 and token.type == "code_inline" and REVIEW_IN_TEXT.fullmatch(token.content):
                children += _review_link(token.content, token)
            else:
                children.append(token)
        block.children = children


def _converter() -> MarkdownIt:
    md = MarkdownIt(
        "commonmark", {"html": False, "breaks": True, "linkify": False, "xhtmlOut": False}
    )
    md.enable(["table", "strikethrough"])
    md.validateLink = _safe_href
    md.add_render_rule("link_open", _link_open)
    md.add_render_rule("image", _image)
    md.core.ruler.push("review_links", _review_links)
    return md


_MD = _converter()


@functools.lru_cache(maxsize=4096)
def safe_html(source: str) -> str:
    return _MD.render(source).strip()
