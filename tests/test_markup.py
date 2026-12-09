import pytest

from tracker.markup import safe_html


def test_formatting_is_rendered():
    assert (
        safe_html("**bold** and `x<y>`")
        == "<p><strong>bold</strong> and <code>x&lt;y&gt;</code></p>"
    )
    assert safe_html("1\n2") == "<p>1<br>\n2</p>"
    assert "<table>" in safe_html("| a | b |\n|---|---|\n| 1 | 2 |")
    assert safe_html("```py\nif a < b:\n```") == (
        '<pre><code class="language-py">if a &lt; b:\n</code></pre>'
    )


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
        "<p><a>a</a> <a>b</a> <a>c</a> "
        '<a href="https://x.dev/p" rel="noopener noreferrer" target="_blank">d</a></p>'
    )


def test_images_become_their_alt_text():
    assert safe_html("![chart](https://e.example/x.png)") == "<p><span>chart</span></p>"
