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
