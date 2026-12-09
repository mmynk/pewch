"""Markdown to HTML that a page can insert as is. Raw HTML in the source shows as text."""

from __future__ import annotations

import functools
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element

import markdown
from markdown.treeprocessors import Treeprocessor

TAGS = frozenset(
    {"p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "em", "code", "pre"}
    | {"blockquote", "ul", "ol", "li", "a", "table", "thead", "tbody", "tr", "th", "td"}
)
LINK_SCHEMES = frozenset({"http", "https", "mailto"})


def _safe_href(href: str) -> bool:
    parts = urlsplit(href.strip())
    if parts.scheme:
        return parts.scheme.lower() in LINK_SCHEMES
    return not href.strip().startswith("//")


class _Allowlist(Treeprocessor):
    """Keeps only plain text tags. An image becomes its alt text, so no page loads a remote file."""

    def run(self, root: Element) -> None:
        for el in root.iter():
            if el is root:
                continue
            if el.tag == "img":
                el.tag, el.text = "span", el.get("alt", "")
            href = el.get("href", "")
            el.attrib.clear()
            if el.tag == "a" and _safe_href(href):
                el.set("href", href)
                el.set("target", "_blank")
                el.set("rel", "noopener noreferrer")
            if el.tag not in TAGS:
                el.tag = "span"


def _converter() -> markdown.Markdown:
    md = markdown.Markdown(
        extensions=["tables", "fenced_code", "sane_lists", "nl2br"], output_format="html"
    )
    md.preprocessors.deregister("html_block")
    md.inlinePatterns.deregister("html")
    md.treeprocessors.register(_Allowlist(md), "allowlist", 5)
    return md


_MD = _converter()


@functools.lru_cache(maxsize=4096)
def safe_html(source: str) -> str:
    return _MD.reset().convert(source)
