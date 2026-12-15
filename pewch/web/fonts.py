"""Downloads the page fonts into static/fonts. The files stay out of git.

Each file is pinned to a version and a SHA-256, so a changed file on the CDN is refused. A
page without the files falls back to system fonts.

    uv run python -m pewch.web.fonts
"""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

FOLDER = Path(__file__).parent / "static" / "fonts"
CDN = "https://cdn.jsdelivr.net/npm/@fontsource-variable/{family}@5.3.1/files/{family}-latin-wght-{style}.woff2"


class Font(NamedTuple):
    family: str
    style: str
    sha256: str

    @property
    def file(self) -> str:
        return f"{self.family}-{self.style}.woff2"

    @property
    def url(self) -> str:
        return CDN.format(family=self.family, style=self.style)


FONTS = (
    Font(
        "merriweather", "normal", "4fbe8dd9c23b1fd62a988bb8a69b8e692d810f773d9ef6ebca2ba2760c7b11ee"
    ),
    Font(
        "merriweather", "italic", "caa1da88ecea68d5d4b79881792675c76e691f5141ae3fef85bd472920436053"
    ),
    Font(
        "instrument-sans",
        "normal",
        "2ee17598a98d8a59e4df8152d015bec9ab8e4d5672cc0ab42bef806b568e3971",
    ),
    Font(
        "jetbrains-mono",
        "normal",
        "18be452724bfdc236c074ca94a249a7f41a86752c7d04ab258ce9ed5651f6a7e",
    ),
)


def _download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=30) as response:
        return response.read()


def fetch(folder: Path = FOLDER, download: Callable[[str], bytes] = _download) -> list[str]:
    """Writes each missing or changed font file, and returns the names it wrote."""
    folder.mkdir(parents=True, exist_ok=True)
    wrote = []
    for font in FONTS:
        path = folder / font.file
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == font.sha256:
            continue
        data = download(font.url)
        digest = hashlib.sha256(data).hexdigest()
        if digest != font.sha256:
            raise ValueError(f"{font.url} has SHA-256 {digest}, expected {font.sha256}")
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".part")
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
        wrote.append(font.file)
    return wrote


def main() -> int:
    try:
        wrote = fetch()
    except (OSError, ValueError) as error:
        print(f"fonts: {error}", file=sys.stderr)
        return 1
    print(f"fonts: wrote {len(wrote)}, {len(FONTS) - len(wrote)} already in place")
    return 0


if __name__ == "__main__":
    sys.exit(main())
