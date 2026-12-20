import subprocess
from pathlib import Path

import pytest

from pewch.system import service


class Systemd:
    """Records each command and answers like systemctl and loginctl."""

    def __init__(self, active=False, linger="Linger=yes", linger_ok=True):
        self.calls = []
        self.active, self.linger, self.linger_ok = active, linger, linger_ok

    def __call__(self, argv):
        self.calls.append(" ".join(argv))
        code, out = 0, ""
        if "is-active" in argv:
            code = 0 if self.active else 3
        elif argv[:2] == ["loginctl", "show-user"]:
            out = self.linger + "\n"
        elif argv[:2] == ["loginctl", "enable-linger"]:
            code = 0 if self.linger_ok else 1
        return subprocess.CompletedProcess(argv, code, out, "")


@pytest.fixture(autouse=True)
def python(monkeypatch):
    monkeypatch.setattr(service.sys, "executable", "/opt/pewch/bin/python")
    monkeypatch.setenv("PATH", "/home/me/.local/bin:/usr/bin")
    monkeypatch.setenv("USER", "me")
    monkeypatch.delenv("PEWCH_HOME", raising=False)


def test_the_unit_runs_this_python_and_stops_only_the_server():
    assert service.unit_text(["--reload", "--name", "big al"], "/a:/b") == (
        "[Unit]\n"
        "Description=Pewch: a chat UI for your coding agents\n"
        "\n"
        "[Service]\n"
        "ExecStart=/opt/pewch/bin/python -m pewch --reload --name 'big al'\n"
        'Environment="PATH=/a:/b"\n'
        "KillMode=process\n"
        "Restart=on-failure\n"
        "RestartSec=2\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def test_a_home_from_the_environment_goes_into_the_unit():
    assert 'Environment="PEWCH_HOME=/srv/pewch"\n' in service.unit_text([], "/a", "/srv/pewch")
    assert "PEWCH_HOME" not in service.unit_text([], "/a")


def test_percent_and_dollar_stay_literal_in_the_unit():
    text = service.unit_text(["--name", "a%b$c"], "/p$x%y")
    assert "ExecStart=/opt/pewch/bin/python -m pewch --name 'a%%b$$c'\n" in text
    assert 'Environment="PATH=/p$$x%%y"\n' in text


def test_install_writes_the_unit_with_this_path_and_starts_it(tmp_path):
    systemd = Systemd()
    notes = service.install(["--reload"], tmp_path / "user", False, systemd)
    unit = (tmp_path / "user" / "pewch.service").read_text()
    assert "ExecStart=/opt/pewch/bin/python -m pewch --reload\n" in unit
    assert 'Environment="PATH=/home/me/.local/bin:/usr/bin"\n' in unit
    assert systemd.calls == [
        "systemctl --user is-active --quiet pewch.service",
        "systemctl --user daemon-reload",
        "systemctl --user enable pewch.service",
        "systemctl --user start pewch.service",
        "loginctl show-user me -p Linger",
    ]
    assert notes == ["started pewch.service; logs: journalctl --user -u pewch"]


def test_install_restarts_a_service_that_runs(tmp_path):
    systemd = Systemd(active=True)
    notes = service.install([], tmp_path, True, systemd)
    assert "systemctl --user restart pewch.service" in systemd.calls
    assert notes[0] == "restarted pewch.service; logs: journalctl --user -u pewch"


def test_install_refuses_while_another_server_holds_the_socket(tmp_path):
    systemd = Systemd()
    with pytest.raises(SystemExit, match="already runs outside the service"):
        service.install([], tmp_path, True, systemd)
    assert not (tmp_path / "pewch.service").exists()


def test_install_turns_on_linger_so_the_server_outlives_the_login(tmp_path):
    systemd = Systemd(linger="Linger=no")
    notes = service.install([], tmp_path, False, systemd)
    assert systemd.calls[-1] == "loginctl enable-linger"
    assert notes[1] == "pewch now runs after you log out (loginctl enable-linger)"
    refused = Systemd(linger="Linger=no", linger_ok=False)
    notes = service.install([], tmp_path, False, refused)
    assert notes[1] == "pewch stops when you log out; run `loginctl enable-linger` to keep it on"


def test_uninstall_stops_and_removes_the_unit(tmp_path):
    (tmp_path / "pewch.service").write_text("x")
    systemd = Systemd()
    assert service.uninstall(tmp_path, systemd) == ["removed pewch.service"]
    assert systemd.calls == [
        "systemctl --user disable --now pewch.service",
        "systemctl --user daemon-reload",
    ]
    assert not (tmp_path / "pewch.service").exists()


def test_a_new_install_keeps_the_path_entries_of_the_old_unit(tmp_path):
    (tmp_path / service.NAME).write_text(
        service.unit_text([], "/home/me/.cargo/bin:/usr/bin:/opt/$x")
    )
    service.install([], tmp_path, running_elsewhere=False, run=Systemd(active=True))
    text = (tmp_path / service.NAME).read_text()
    assert 'Environment="PATH=/home/me/.local/bin:/usr/bin:/home/me/.cargo/bin:/opt/$$x"\n' in text


def test_a_first_install_takes_the_path_of_its_shell(tmp_path):
    service.install([], tmp_path, running_elsewhere=False, run=Systemd())
    text = (tmp_path / service.NAME).read_text()
    assert 'Environment="PATH=/home/me/.local/bin:/usr/bin"\n' in text


def test_a_host_without_systemd_gets_a_plain_message(monkeypatch):
    monkeypatch.setattr(service.shutil, "which", lambda name: None)
    with pytest.raises(SystemExit, match="systemd user service, and systemctl is missing"):
        service.install([], Path("/nowhere"), False)
