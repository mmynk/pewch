import os

from tracker.reload import snapshot, syntax_error


def test_snapshot_sees_an_edit_and_skips_bytecode(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "b.py").write_text("")
    (tmp_path / "data.json").write_text("{}")
    before = snapshot(tmp_path)
    assert list(before) == [str(tmp_path / "a.py")]
    stat = (tmp_path / "a.py").stat()
    os.utime(tmp_path / "a.py", ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))
    assert snapshot(tmp_path) != before


def test_syntax_error_names_the_file_and_line(tmp_path):
    (tmp_path / "good.py").write_text("x = 1\n")
    assert syntax_error(tmp_path) is None
    (tmp_path / "bad.py").write_text("x = 1\ndef (:\n")
    assert syntax_error(tmp_path) == "bad.py:2: invalid syntax"
    assert not (tmp_path / "__pycache__").exists()
