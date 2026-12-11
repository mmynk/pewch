"""Files the user attaches to a chat. Each file goes into a private folder per chat, and the
message names its path, so Claude reads it with its own tools."""

from __future__ import annotations

import os
import re
import shutil
import uuid
from pathlib import Path

MAX_BYTES = 20 * 1024 * 1024
ATTACHED = "Attached file: "
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
_CHAT_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


class UploadError(ValueError):
    pass


def safe_name(name: str) -> str:
    """Keeps the base name readable and makes it safe as one path part."""
    base = _UNSAFE.sub("_", Path(name.replace("\\", "/")).name).lstrip(".")
    return base[-100:] or "file"


class Uploads:
    def __init__(self, root: Path):
        self.root = root

    def _folder(self, chat_id: str) -> Path:
        if not _CHAT_ID.fullmatch(chat_id):
            raise UploadError("unsafe chat id")
        return self.root / chat_id

    def save(self, chat_id: str, name: str, data: bytes) -> Path:
        if len(data) > MAX_BYTES:
            raise UploadError(f"a file can have at most {MAX_BYTES // (1024 * 1024)} MB")
        folder = self._folder(chat_id) / uuid.uuid4().hex[:8]
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        folder.mkdir(mode=0o700, parents=True)
        path = folder / safe_name(name)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        return path

    def remove(self, chat_id: str) -> None:
        shutil.rmtree(self._folder(chat_id), ignore_errors=True)

    def owns(self, chat_id: str, path: str) -> bool:
        """True when the path is a file that this chat attached."""
        file = Path(path)
        return (
            file.is_absolute()
            and file.parent.parent == self._folder(chat_id)
            and ".." not in file.parts
            and file.is_file()
        )


def with_files(text: str, paths: list[str]) -> str:
    """Adds one line per file after the text."""
    if not paths:
        return text
    lines = "\n".join(f"{ATTACHED}{p}" for p in paths)
    return f"{text.rstrip()}\n\n{lines}" if text.strip() else lines
