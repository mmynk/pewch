import plistlib
import socket
import subprocess
from pathlib import Path

import pytest

from pewch.system import launchd

LABEL = launchd.LABEL


class Launchctl:
    """Records each command. An agent that boots out stays loaded for `slow` more looks."""

    def __init__(self, loaded=False, desktop=True, slow=0, pid=True):
        self.calls = []
        self.loaded, self.desktop, self.slow = loaded, desktop, slow
        self.leaving, self.pid = False, pid

    def __call__(self, argv):
        self.calls.append(" ".join(argv[1:]))
        code = 0
        if argv[1] == "print" and argv[2].endswith(LABEL):
            code = 0 if self.loaded else 113
            if self.leaving:
                self.slow -= 1
                self.loaded = self.slow > 0
        elif argv[1] == "print":
            code = 0 if self.desktop else 113
        elif argv[1] == "bootout":
            self.leaving = True
            self.loaded = self.loaded and self.slow > 0
        elif argv[1] == "bootstrap":
            code = 5 if self.loaded else 0
        out = "\tstate = running\n\tpid = 812\n" if self.pid else "\tstate = not running\n"
        return subprocess.CompletedProcess(argv, code, out, "")


@pytest.fixture(autouse=True)
def mac(monkeypatch):
    monkeypatch.setattr(launchd.sys, "executable", "/opt/pewch/bin/python")
    monkeypatch.setattr(launchd, "_domain", lambda: "gui/501")
    monkeypatch.setenv("PATH", "/opt/homebrew/bin:/usr/bin")
    monkeypatch.delenv("PEWCH_HOME", raising=False)


def read(folder):
    return plistlib.loads((folder / f"{LABEL}.plist").read_bytes())


def test_install_writes_the_agent_and_starts_it(tmp_path):
    run = Launchctl()
    notes = launchd.install(
        ["--name", "big al"], tmp_path / "agents", False, Path("/h/l.log"), run=run
    )
    assert read(tmp_path / "agents") == {
        "Label": "io.github.mmynk.pewch",
        "ProgramArguments": ["/opt/pewch/bin/python", "-m", "pewch", "--name", "big al"],
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/bin"},
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ProcessType": "Interactive",
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": "/h/l.log",
    }
    assert run.calls == [
        "print gui/501",
        "print gui/501/io.github.mmynk.pewch",
        "enable gui/501/io.github.mmynk.pewch",
        f"bootstrap gui/501 {tmp_path}/agents/io.github.mmynk.pewch.plist",
    ]
    assert notes[0] == "started io.github.mmynk.pewch; errors: /h/l.log"


def test_a_new_install_waits_for_the_old_server_and_keeps_its_path(tmp_path, monkeypatch):
    monkeypatch.setenv("PEWCH_HOME", "/srv/pewch")
    old = launchd.agent_plist([], "/Users/me/.cargo/bin:/usr/bin", Path("/l"))
    (tmp_path / f"{LABEL}.plist").write_bytes(old)
    run = Launchctl(loaded=True, slow=2)
    notes = launchd.install([], tmp_path, True, Path("/l"), run=run)
    assert notes[0].startswith("restarted ")
    assert read(tmp_path)["EnvironmentVariables"] == {
        "PATH": "/opt/homebrew/bin:/usr/bin:/Users/me/.cargo/bin",
        "PEWCH_HOME": "/srv/pewch",
    }


@pytest.mark.parametrize(
    ("run", "elsewhere", "message"),
    [
        (Launchctl(desktop=False), False, "log in on the Mac's own screen"),
        (Launchctl(), True, "already runs outside the service"),
        (Launchctl(loaded=True, pid=False), True, "already runs outside the service"),
    ],
)
def test_install_refuses_and_writes_nothing(tmp_path, run, elsewhere, message):
    with pytest.raises(SystemExit, match=message):
        launchd.install([], tmp_path, elsewhere, Path("/l"), tmp_path / "config.toml", run)
    assert list(tmp_path.iterdir()) == []


def test_install_repairs_a_damaged_agent(tmp_path):
    (tmp_path / f"{LABEL}.plist").write_text("<plist><dict>")
    launchd.install([], tmp_path, False, Path("/l"), run=Launchctl())
    assert read(tmp_path)["Label"] == LABEL


def test_the_port_is_tested_after_the_old_server_ends(tmp_path, monkeypatch):
    """The old server may hold the port itself, from its --port option."""
    run = Launchctl(loaded=True, slow=1)
    monkeypatch.setattr(launchd, "_in_use", lambda port: run.loaded)
    config = tmp_path / "config.toml"
    notes = launchd.install([], tmp_path, True, Path("/l"), config, run)
    assert config.read_text() == "port = 8765\n"
    assert any("every account on this Mac" in note for note in notes)


def test_uninstall_stops_and_removes_the_agent(tmp_path):
    (tmp_path / f"{LABEL}.plist").write_text("x")
    run = Launchctl(loaded=True)
    assert launchd.uninstall(tmp_path, run) == ["removed io.github.mmynk.pewch"]
    assert run.calls[0] == "bootout gui/501/io.github.mmynk.pewch"
    assert list(tmp_path.iterdir()) == []


def test_a_new_mac_gets_a_port_and_an_old_config_stays(tmp_path, monkeypatch):
    monkeypatch.setattr(launchd, "_in_use", lambda port: False)
    config = tmp_path / "config.toml"
    launchd.write_config(config)
    assert config.read_text() == "port = 8765\n"
    config.write_text('name = "mac"\n')
    (note,) = launchd.write_config(config)
    assert "add port = 8765" in note
    assert config.read_text() == 'name = "mac"\n'


def test_a_port_that_another_program_holds_is_not_written(tmp_path, monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as other:
        monkeypatch.setattr(launchd, "PORT", other.getsockname()[1])
        with pytest.raises(SystemExit, match="uses port"):
            launchd.write_config(tmp_path / "config.toml")
    assert list(tmp_path.iterdir()) == []
