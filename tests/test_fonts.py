import hashlib

import pytest

from pewch.web import fonts


def test_writes_each_font_and_skips_a_file_in_place(tmp_path, monkeypatch):
    data = {f.url: f"font {f.file}".encode() for f in fonts.FONTS}
    pinned = tuple(f._replace(sha256=hashlib.sha256(data[f.url]).hexdigest()) for f in fonts.FONTS)
    monkeypatch.setattr(fonts, "FONTS", pinned)
    asked = []

    def download(url):
        asked.append(url)
        return data[url]

    assert fonts.fetch(tmp_path, download) == [
        "merriweather-normal.woff2",
        "merriweather-italic.woff2",
        "instrument-sans-normal.woff2",
        "jetbrains-mono-normal.woff2",
    ]
    assert (
        tmp_path / "merriweather-normal.woff2"
    ).read_bytes() == b"font merriweather-normal.woff2"
    assert fonts.fetch(tmp_path, download) == []
    assert len(asked) == 4


def test_refuses_a_file_with_another_hash(tmp_path):
    with pytest.raises(ValueError, match="expected 4fbe8dd9"):
        fonts.fetch(tmp_path, lambda url: b"changed on the CDN")
    assert list(tmp_path.iterdir()) == []


def test_urls_are_pinned():
    assert fonts.FONTS[0].url == (
        "https://cdn.jsdelivr.net/npm/@fontsource-variable/merriweather@5.3.1"
        "/files/merriweather-latin-wght-normal.woff2"
    )
