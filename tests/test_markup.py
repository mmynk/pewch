import pytest

from tracker.markup import safe_html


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


def test_images_become_their_alt_text():
    assert safe_html("![chart <b>](https://e.example/x.png)") == (
        "<p><span>chart &lt;b&gt;</span></p>"
    )
