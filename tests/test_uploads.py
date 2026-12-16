import os
import time

import pytest

from pewch.chat.uploads import UploadError, Uploads, safe_name, with_files


@pytest.mark.parametrize(
    ("name", "safe"),
    [
        ("shot.png", "shot.png"),
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\me\\notes v2.md", "notes_v2.md"),
        (".bashrc", "bashrc"),
        ("..", "file"),
        ("", "file"),
    ],
)
def test_safe_name(name, safe):
    assert safe_name(name) == safe


def test_with_files():
    assert with_files("hi", []) == "hi"
    assert with_files("  hi \n", ["/u/a.png", "/u/b.txt"]) == (
        "  hi\n\nAttached file: /u/a.png\nAttached file: /u/b.txt"
    )
    assert with_files(" ", ["/u/a.png"]) == "Attached file: /u/a.png"


def test_an_unsafe_chat_id_is_refused(tmp_path):
    with pytest.raises(UploadError):
        Uploads(tmp_path).save("../x", "a", b"a")


def test_the_sweep_keeps_the_files_that_a_message_names(tmp_path, store):
    uploads = Uploads(tmp_path / "uploads")
    store.create_chat("c1")
    store.create_chat("gone")
    sent = uploads.save("c1", "sent.png", b"1")
    unsent = uploads.save("c1", "unsent.txt", b"2")
    fresh = uploads.save("c1", "fresh.txt", b"3")
    orphan = uploads.save("gone", "x.txt", b"4")
    store.delete_chat("gone")
    store.add_chat_message("c1", "user", with_files("look", [str(sent)]))
    old = time.time() - 2 * 24 * 3600
    for path in (sent, unsent):
        os.utime(path.parent, (old, old))
    assert uploads.sweep(store) == 2
    assert [p.exists() for p in (sent, unsent, fresh, orphan)] == [True, False, True, False]
    assert sorted(f.name for f in (tmp_path / "uploads").iterdir()) == ["c1"]


def test_the_sweep_without_uploads_does_nothing(tmp_path, store):
    assert Uploads(tmp_path / "none").sweep(store) == 0
    assert not (tmp_path / "none").exists()
