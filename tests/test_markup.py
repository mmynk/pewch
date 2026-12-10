import re

import pytest

from tracker.markup import TextLink, safe_html, set_text_links


def test_formatting_is_rendered():
    assert safe_html("**bold** and `x<y>`") == (
        "<p><strong>bold</strong> and <code>x&lt;y&gt;</code></p>"
    )
    assert safe_html("1\n2") == "<p>1<br>\n2</p>"
    assert safe_html("~~gone~~") == "<p><s>gone</s></p>"
    assert "<table>" in safe_html("Text\n| a | b |\n|---|---|\n| 1 | 2 |")
    assert safe_html("```py\nif a < b:\n```") == (
        '<pre><code class="language-py">if a &lt; b:\n</code></pre>'
    )


def test_lists_follow_the_dialect_claude_writes():
    assert safe_html("Two points:\n- a\n- b") == (
        "<p>Two points:</p>\n<ul>\n<li>a</li>\n<li>b</li>\n</ul>"
    )
    assert safe_html("- a\n  - nested\n- b").count("<ul>") == 2


@pytest.mark.parametrize(
    "source",
    [
        "<script>alert(1)</script>",
        "<img src=x onerror=alert(1)>",
        "<div onclick=x>hi</div>",
        "<!-- c --> <![CDATA[x]]>",
        "text <b onmouseover=x>b</b>",
    ],
)
def test_raw_html_is_shown_as_text(source):
    out = safe_html(source)
    assert "<" not in out.removeprefix("<p>").removesuffix("</p>")


def test_links_keep_only_safe_targets():
    out = safe_html(
        "[a](javascript:alert(1)) [b](JaVaScRiPt:x) [c](//evil.example) [d](https://x.dev/p)"
    )
    assert out == (
        "<p>[a](javascript:alert(1)) [b](JaVaScRiPt:x) [c](//evil.example) "
        '<a href="https://x.dev/p" target="_blank" rel="noopener noreferrer">d</a></p>'
    )


def test_a_url_with_a_scheme_becomes_a_link_and_a_bare_name_does_not():
    assert safe_html("see https://x.dev/p?q=1, and www.x.dev too; notes.py stays") == (
        '<p>see <a href="https://x.dev/p?q=1" target="_blank" rel="noopener noreferrer">'
        "https://x.dev/p?q=1</a>, and www.x.dev too; notes.py stays</p>"
    )
    assert safe_html("`https://x.dev/p`") == "<p><code>https://x.dev/p</code></p>"


def test_images_become_their_alt_text():
    assert safe_html("![chart <b>](https://e.example/x.png)") == (
        "<p><span>chart &lt;b&gt;</span></p>"
    )


@pytest.fixture
def issue_links():
    set_text_links([TextLink(re.compile(r"\bGH-\d+\b"), "https://example.dev/issues/{match}")])
    yield
    set_text_links([])


def test_text_link_ids_become_links_wherever_claude_writes_them(issue_links):
    link = (
        '<a href="https://example.dev/issues/GH-123" target="_blank" '
        'rel="noopener noreferrer">{}</a>'
    )
    assert safe_html("See GH-123, then XGH-9.") == (
        f"<p>See {link.format('GH-123')}, then XGH-9.</p>"
    )
    assert safe_html("`GH-123`") == f"<p>{link.format('<code>GH-123</code>')}</p>"
    assert safe_html("`git show GH-123`") == "<p><code>git show GH-123</code></p>"
    assert safe_html("[GH-123 fix](https://x.dev/p)") == (
        '<p><a href="https://x.dev/p" target="_blank" rel="noopener noreferrer">GH-123 fix</a></p>'
    )
    assert safe_html("[the fix](https://x.dev/GH-123) GH-123") == (
        '<p><a href="https://x.dev/GH-123" target="_blank" rel="noopener noreferrer">the fix</a> '
        f"{link.format('GH-123')}</p>"
    )


def test_no_rule_means_no_link():
    assert safe_html("See GH-123.") == "<p>See GH-123.</p>"


def test_a_rule_with_an_unsafe_url_is_dropped():
    set_text_links([TextLink(re.compile(r"GH-\d+"), "javascript:alert('{match}')")])
    try:
        assert safe_html("GH-1") == "<p>GH-1</p>"
    finally:
        set_text_links([])


def test_the_example_extension_links_review_ids():
    from tracker.plugins.example import EXTENSION

    set_text_links(EXTENSION.text_links)
    try:
        assert 'href="https://reviews.example.dev/PR-123"' in safe_html("PR-123")
    finally:
        set_text_links([])
