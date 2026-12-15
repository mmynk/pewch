import os
from pathlib import PurePosixPath

import pytest

from pewch.web.docs import DocIndex, is_public, render_markdown


@pytest.fixture
def root(tmp_path):
    (tmp_path / "explainers" / "alphas").mkdir(parents=True)
    (tmp_path / "explainers" / "alphas" / "hello.html").write_text(
        "<html><head><title>Alpha hello &amp; keys</title><style>.x{}</style></head>"
        "<body><h1>Other</h1><script>var secret = 1;</script><p>The beta holds words.</p>"
        "</body></html>"
    )
    (tmp_path / "explainers" / "no-title.html").write_text("<p>Body only, about gammas.</p>")
    (tmp_path / "notes.md").write_text("Intro line\n# Gamma rules for alphas\n\nGammas split.")
    (tmp_path / "misc_short-note.md").write_text("no heading, beta word here")
    (tmp_path / "scratch").mkdir()
    (tmp_path / "scratch" / "private.md").write_text("# Private list")
    (tmp_path / "explainers" / "scratch").mkdir()
    (tmp_path / "explainers" / "scratch" / "deep.html").write_text("<title>Deep</title>")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD.md").write_text("# git")
    (tmp_path / "plan.json").write_text('{"key": "x"}')
    (tmp_path / "chart.png").write_bytes(b"\x89PNG")
    return tmp_path


def test_index_lists_docs_and_titles_only(root):
    docs = {d.path: d.title for d in DocIndex(root).docs()}
    assert docs == {
        "explainers/no-title.html": "no title",
        "explainers/alphas/hello.html": "Alpha hello & keys",
        "misc_short-note.md": "misc short note",
        "notes.md": "Gamma rules for alphas",
    }


def test_html_text_drops_scripts_and_styles(root):
    (doc,) = [d for d in DocIndex(root).docs() if d.path.endswith("hello.html")]
    assert doc.text == "Alpha hello & keys Other The beta holds words."


@pytest.mark.parametrize(
    ("path", "public"),
    [
        ("explainers/a.html", True),
        ("notes.md", True),
        ("style.css", True),
        ("scratch/a.md", False),
        ("x/scratch/a.html", False),
        (".git/config.txt", False),
        ("plan.json", False),
        ("chart.png", False),
        ("tool.py", False),
    ],
)
def test_is_public(path, public):
    assert is_public(PurePosixPath(path)) is public


def test_search_ranks_title_and_path_hits_first(root):
    assert [doc.path for doc, _ in DocIndex(root).search("alpha")] == [
        "explainers/alphas/hello.html",
        "notes.md",
    ]


def test_search_needs_every_term(root):
    found = {doc.path for doc, _ in DocIndex(root).search("beta")}
    assert found == {"explainers/alphas/hello.html", "misc_short-note.md"}
    assert [doc.path for doc, _ in DocIndex(root).search("alpha gammas")] == ["notes.md"]
    assert DocIndex(root).search("   ") == []


def test_search_snippet_holds_the_match(root):
    ((_, snippet),) = DocIndex(root).search("holds words")
    assert "The beta holds words." in snippet


def test_changed_file_is_read_again(root):
    index = DocIndex(root)
    index.docs()
    notes = root / "notes.md"
    notes.write_text("# New title")
    stat = notes.stat()
    os.utime(notes, (stat.st_atime, stat.st_mtime + 5))
    assert {d.path: d.title for d in index.docs()}["notes.md"] == "New title"


def test_deleted_file_leaves_the_index(root):
    index = DocIndex(root)
    index.docs()
    (root / "notes.md").unlink()
    assert "notes.md" not in {d.path for d in index.docs()}


def test_markdown_renders_tables_and_escapes_the_title():
    page = render_markdown("# A <b> title\n\n| a | b |\n|---|---|\n| 1 | 2 |\n", "x/y.md")
    assert "<title>A &lt;b&gt; title</title>" in page
    assert "<td>1</td>" in page
    assert "x/y.md" in page
