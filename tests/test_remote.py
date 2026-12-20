import subprocess
from pathlib import Path

import pytest

from pewch.hosts import remote
from pewch.hosts.remote import add, install_script, installed_from, list_hosts, on_host, remove


class Shell:
    """Answers ssh and uv like a reachable host. `uv` is the path that `command -v uv` prints."""

    def __init__(self, uv="/home/me/.local/bin/uv\n", fail=None):
        self.calls, self.data = [], []
        self.uv, self.fail = uv, fail

    def __call__(self, argv, data=None):
        self.calls.append(argv)
        self.data.append(data)
        text = " ".join(argv)
        if self.fail and self.fail in text:
            return subprocess.CompletedProcess(argv, 1, "", "it broke\n")
        if argv[0] == "uv":
            out = Path(argv[argv.index("--out-dir") + 1])
            (out / "pewch-0.1.0-py3-none-any.whl").write_bytes(b"wheel")
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "command -v uv" in text:
            return subprocess.CompletedProcess(argv, 0 if self.uv else 1, self.uv, "")
        if "tool install" in text:
            out = "started pewch.service; logs: journalctl --user -u pewch\n"
            return subprocess.CompletedProcess(
                argv, 0, out + "PEWCH_SOCKET=/home/me/.pewch/pewch.sock\n", ""
            )
        return subprocess.CompletedProcess(argv, 0, "", "")


@pytest.fixture
def source(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "pyproject.toml").write_text("")
    return tmp_path / "src"


def test_commands_on_the_host_run_in_its_login_shell_and_never_ask():
    assert on_host("devbox", "echo $HOME") == [
        "ssh", "-o", "BatchMode=yes", "devbox", "$SHELL -lc 'echo $HOME'"
    ]  # fmt: skip


def test_the_install_script_installs_the_build_and_starts_the_service():
    assert install_script("~/.local/bin/uv", "pewch-0.1.0-py3-none-any.whl") == (
        "set -e\n"
        "dir=$(mktemp -d)\n"
        'cat > "$dir/pewch-0.1.0-py3-none-any.whl"\n'
        "~/.local/bin/uv tool install --force --reinstall --quiet "
        '"$dir/pewch-0.1.0-py3-none-any.whl"\n'
        'rm -rf "$dir"\n'
        '"$(~/.local/bin/uv tool dir --bin)/pewch" service install\n'
        'echo "PEWCH_SOCKET=${PEWCH_HOME:-$HOME/.pewch}/pewch.sock"'
    )


def test_the_install_script_installs_a_git_source_without_a_build():
    script = install_script("uv", "git+https://github.com/me/pewch@abc123")
    assert script.splitlines()[1:] == [
        "uv tool install --force --reinstall --quiet git+https://github.com/me/pewch@abc123",
        '"$(uv tool dir --bin)/pewch" service install',
        'echo "PEWCH_SOCKET=${PEWCH_HOME:-$HOME/.pewch}/pewch.sock"',
    ]


def test_add_has_the_host_install_the_hub_commit(tmp_path):
    shell, said = Shell(), []
    source = "git+https://github.com/me/pewch@abc123"
    add("devbox", tmp_path / "remotes", source, shell, ask=None, say=said.append)
    assert not any(c[0] == "uv" for c in shell.calls)
    assert f"tool install --force --reinstall --quiet {source}" in shell.calls[2][4]
    assert shell.data[2] is None
    assert said[0] == f"installing {source} on devbox"
    assert (tmp_path / "remotes" / "devbox").read_text() == "/home/me/.pewch/pewch.sock\n"


def test_installed_from_prefers_a_source_folder_then_the_git_commit(tmp_path, source):
    assert installed_from(source) == source
    git = '{"url": "https://github.com/me/pewch", "vcs_info": {"vcs": "git", "commit_id": "abc"}}'
    assert installed_from(tmp_path, git) == "git+https://github.com/me/pewch@abc"
    folder = f'{{"url": "file://{source}", "dir_info": {{}}}}'
    assert installed_from(tmp_path, folder) == source
    with pytest.raises(SystemExit, match="neither git nor a source folder"):
        installed_from(tmp_path, '{"url": "file:///tmp/pewch-0.1.0-py3-none-any.whl"}')


def test_add_installs_this_build_and_names_the_host_for_the_hub(tmp_path, source):
    shell, said = Shell(), []
    add("devbox", tmp_path / "remotes", source, shell, ask=None, say=said.append)
    assert [c[:4] if c[0] == "ssh" else c[:2] for c in shell.calls] == [
        ["ssh", "-o", "BatchMode=yes", "devbox"],
        ["ssh", "-o", "BatchMode=yes", "devbox"],
        ["uv", "build"],
        ["ssh", "-o", "BatchMode=yes", "devbox"],
    ]
    assert shell.calls[0][4] == "true"
    assert "/home/me/.local/bin/uv tool install" in shell.calls[3][4]
    assert shell.data[3] == b"wheel"
    assert (tmp_path / "remotes" / "devbox").read_text() == "/home/me/.pewch/pewch.sock\n"
    assert said == [
        "installing pewch-0.1.0-py3-none-any.whl on devbox",
        "devbox: started pewch.service; logs: journalctl --user -u pewch",
        "added devbox; this hub connects to it within a few seconds",
    ]


def test_add_asks_before_it_installs_uv(tmp_path, source):
    shell = Shell(uv="")
    with pytest.raises(SystemExit, match="pewch needs uv on devbox"):
        add("devbox", tmp_path / "remotes", source, shell, ask=lambda _: "n", say=print)
    assert not any(remote.UV_INSTALL in " ".join(c) for c in shell.calls)
    shell = Shell(uv="")
    add("devbox", tmp_path / "remotes", source, shell, ask=lambda _: "y", say=print)
    assert shell.calls[2][4] == f"$SHELL -lc '{remote.UV_INSTALL}'"
    assert "~/.local/bin/uv tool install" in shell.calls[4][4]


def test_add_stops_at_the_first_failure_and_names_the_host_nowhere(tmp_path, source):
    with pytest.raises(SystemExit, match="ssh devbox failed: it broke"):
        add("devbox", tmp_path / "remotes", source, Shell(fail=" true"), ask=None, say=print)
    with pytest.raises(SystemExit, match="installing pewch on devbox failed: it broke"):
        add("devbox", tmp_path / "remotes", source, Shell(fail="tool install"), ask=None, say=print)
    assert not (tmp_path / "remotes" / "devbox").exists()


def test_add_needs_a_source_folder_and_a_plain_name(tmp_path):
    with pytest.raises(SystemExit, match="not a pewch source folder"):
        add("devbox", tmp_path / "remotes", tmp_path, Shell(), ask=None, say=print)
    with pytest.raises(SystemExit, match="lowercase letters, digits and -"):
        add("Big.Al", tmp_path / "remotes", tmp_path, Shell(), ask=None, say=print)


def test_remove_and_list(tmp_path):
    (tmp_path / "remotes").mkdir()
    (tmp_path / "remotes" / "devbox").write_text("/home/me/.pewch/pewch.sock\n")
    said = []
    list_hosts(tmp_path / "remotes", tmp_path / "hosts", said.append)
    assert said == ["devbox\tnot connected"]
    remove("devbox", tmp_path / "remotes", said.append)
    assert said[-1] == "removed devbox; pewch still runs there"
    assert not (tmp_path / "remotes" / "devbox").exists()
    with pytest.raises(SystemExit, match="no host devbox"):
        remove("devbox", tmp_path / "remotes", said.append)
