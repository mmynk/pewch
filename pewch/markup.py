"""Markdown to HTML that a page can insert as is. Raw HTML in the source shows as text.

The parser follows CommonMark with GitHub tables and strikethrough, because Claude writes
that dialect: a list can start right after a line of text, and a nested list uses two spaces.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml
from markdown_it.rules_core import StateCore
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


@dataclass(frozen=True)
class TextLink:
    """Links each match of `pattern` in prose, and in a code span that holds only a match.
    `url` holds `{match}` for the matched text."""

    pattern: re.Pattern[str]
    url: str


_text_links: tuple[TextLink, ...] = ()


def set_text_links(rules: Sequence[TextLink]) -> None:
    global _text_links
    _text_links = tuple(r for r in rules if _safe_href(r.url.format(match="x")))
    safe_html.cache_clear()


def _link(href: str, inner: Token) -> list[Token]:
    return [Token("link_open", "a", 1, attrs={"href": href}), inner, Token("link_close", "a", -1)]


def _first_match(text: str, at: int) -> tuple[re.Match[str], TextLink] | None:
    found = [(m, r) for r in _text_links if (m := r.pattern.search(text, at))]
    return min(found, key=lambda f: f[0].start()) if found else None


def _split_links(text: str) -> list[Token] | None:
    tokens, start = [], 0
    while hit := _first_match(text, start):
        match, rule = hit
        if match.end() == match.start():
            break
        if match.start() > start:
            tokens.append(Token("text", "", 0, content=text[start : match.start()]))
        inner = Token("text", "", 0, content=match.group())
        tokens += _link(rule.url.format(match=match.group()), inner)
        start = match.end()
    if not tokens:
        return None
    if start < len(text):
        tokens.append(Token("text", "", 0, content=text[start:]))
    return tokens


def _code_link(code: str) -> str | None:
    rule = next((r for r in _text_links if r.pattern.fullmatch(code)), None)
    return rule.url.format(match=code) if rule else None


def _text_links_rule(state: StateCore) -> None:
    """Links each rule's match outside a link, also one written as plain text or as code."""
    if not _text_links:
        return
    for block in state.tokens:
        if block.type != "inline" or not block.children:
            continue
        children, depth = [], 0
        for token in block.children:
            depth += {"link_open": 1, "link_close": -1}.get(token.type, 0)
            split = _split_links(token.content) if depth == 0 and token.type == "text" else None
            href = _code_link(token.content) if depth == 0 and token.type == "code_inline" else None
            if split:
                children += split
            elif href:
                children += _link(href, token)
            else:
                children.append(token)
        block.children = children


def _converter() -> MarkdownIt:
    md = MarkdownIt(
        "commonmark", {"html": False, "breaks": True, "linkify": True, "xhtmlOut": False}
    )
    md.enable(["table", "strikethrough", "linkify"])
    # Only text with a scheme is a link, so a file name such as notes.py stays text.
    md.linkify.set({"fuzzy_link": False, "fuzzy_email": False})
    md.validateLink = _safe_href
    md.add_render_rule("link_open", _link_open)
    md.add_render_rule("image", _image)
    md.core.ruler.push("text_links", _text_links_rule)
    return md


_MD = _converter()


@functools.lru_cache(maxsize=4096)
def safe_html(source: str) -> str:
    return _MD.render(source).strip()
