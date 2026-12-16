"""Files the user attaches to a chat. Each file goes into a private folder per chat, and the
message names its path, so Claude reads it with its own tools."""

from __future__ import annotations

import os
import re
import shutil
import time
import uuid
from pathlib import Path

from ..store import Store

MAX_BYTES = 20 * 1024 * 1024
GRACE_S = 24 * 3600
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

    def sweep(self, store: Store, grace_s: float = GRACE_S) -> int:
        """Removes the folder of each chat that the store does not hold, and each upload that no
        message names once it is older than grace_s. The grace keeps a file that waits to be
        sent. Returns how many it removed."""
        if not self.root.is_dir():
            return 0
        named: dict[str, set[str]] = {chat["id"]: set() for chat in store.chats()}
        for chat_id, text in store.user_texts_with(ATTACHED):
            if chat_id in named:
                named[chat_id].update(split_files(text)[1])
        cutoff = time.time() - grace_s
        removed = 0
        for folder in self.root.iterdir():
            if not folder.is_dir():
                continue
            if folder.name not in named:
                shutil.rmtree(folder, ignore_errors=True)
                removed += 1
                continue
            for upload in folder.iterdir():
                files = {str(f) for f in upload.iterdir()} if upload.is_dir() else set()
                if files & named[folder.name] or upload.stat().st_mtime > cutoff:
                    continue
                if upload.is_dir():
                    shutil.rmtree(upload, ignore_errors=True)
                else:
                    upload.unlink()
                removed += 1
        return removed

    def owns(self, chat_id: str, path: str) -> bool:
        """True when the path is a file that this chat attached."""
        file = Path(path)
        return (
            file.is_absolute()
            and file.parent.parent == self._folder(chat_id)
            and ".." not in file.parts
            and file.is_file()
        )


def split_files(text: str) -> tuple[str, list[str]]:
    """Takes the attached-file lines from the end of a message."""
    lines = text.rstrip().split("\n")
    paths: list[str] = []
    while lines and lines[-1].startswith(ATTACHED):
        paths.insert(0, lines.pop()[len(ATTACHED) :].strip())
    return "\n".join(lines), paths


def with_files(text: str, paths: list[str]) -> str:
    """Adds one line per file after the text."""
    if not paths:
        return text
    lines = "\n".join(f"{ATTACHED}{p}" for p in paths)
    return f"{text.rstrip()}\n\n{lines}" if text.strip() else lines
