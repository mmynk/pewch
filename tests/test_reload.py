import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pewch
from pewch.system.reload import PACKAGE, snapshot, syntax_error


def test_the_watched_root_is_the_whole_package():
    assert Path(pewch.__file__).parent == PACKAGE
    assert str(PACKAGE / "agents" / "claude.py") in snapshot()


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


CHILD = "#!/bin/sh\ntrap '' TERM\nwhile :; do sleep 0.05; done\n"
"""A server that ignores SIGTERM, so the supervisor must wait out the grace and kill it."""


def test_repeated_stop_signals_end_the_server_once(tmp_path):
    child = tmp_path / "child.sh"
    child.write_text(CHILD)
    child.chmod(0o755)
    code = (
        "import sys; from pewch.system import reload; reload.STOP_GRACE_S = 1.0; "
        f"sys.executable = {str(child)!r}; reload.supervise([], [], poll_s=0.1)"
    )
    supervisor = subprocess.Popen([sys.executable, "-c", code], cwd=Path(__file__).parents[1])
    children = Path(f"/proc/{supervisor.pid}/task/{supervisor.pid}/children")
    for _ in range(100):
        if children.read_text().split():
            break
        time.sleep(0.05)
    server = int(children.read_text().split()[0])
    first = time.monotonic()
    while supervisor.poll() is None and time.monotonic() - first < 6:
        supervisor.send_signal(signal.SIGTERM)
        time.sleep(0.2)
    took = time.monotonic() - first
    assert (supervisor.wait(5), took < 2.0) == (0, True)
    assert not Path(f"/proc/{server}").exists()


def start_supervisor(tmp_path, script):
    child = tmp_path / "child.sh"
    child.write_text(script)
    child.chmod(0o755)
    code = (
        "import sys; from pewch.system import reload; "
        f"sys.executable = {str(child)!r}; reload.supervise([], [], poll_s=0.1)"
    )
    supervisor = subprocess.Popen([sys.executable, "-c", code], cwd=Path(__file__).parents[1])
    children = Path(f"/proc/{supervisor.pid}/task/{supervisor.pid}/children")
    for _ in range(100):
        if supervisor.poll() is not None or children.read_text().split():
            break
        time.sleep(0.05)
    return supervisor, children


def test_the_server_ends_when_the_supervisor_is_killed(tmp_path):
    supervisor, children = start_supervisor(tmp_path, "#!/bin/sh\nwhile :; do sleep 0.05; done\n")
    server = int(children.read_text().split()[0])
    supervisor.kill()
    supervisor.wait(5)
    for _ in range(40):
        if not Path(f"/proc/{server}").exists():
            break
        time.sleep(0.05)
    assert not Path(f"/proc/{server}").exists()


def test_the_supervisor_exits_when_the_server_exits_by_itself(tmp_path):
    supervisor, _ = start_supervisor(tmp_path, "#!/bin/sh\nsleep 0.3\nexit 3\n")
    assert supervisor.wait(5) == 3
