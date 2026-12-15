import asyncio
import sys
from pathlib import Path

import pytest

from pewch.hosts import connections
from pewch.hosts.connections import Connections, ssh_command
from pewch.hosts.hub import listening

FAKE_SSH = [sys.executable, "-I", str(Path(__file__).with_name("fake_ssh.py"))]


@pytest.fixture
def folders(tmp_path, monkeypatch):
    monkeypatch.setattr(connections, "FIRST_WAIT_S", 0.1)
    monkeypatch.setattr(connections, "SCAN_S", 0.05)
    (tmp_path / "remotes").mkdir()
    (tmp_path / "hosts").mkdir()
    return tmp_path


async def until(check, what):
    for _ in range(100):
        if check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"{what} did not happen")


def up(folder, name):
    sock = folder / "hosts" / f"{name}.sock"
    return sock.is_socket() and listening(sock)


def starts(folder):
    log = folder / "ssh.log"
    return log.read_text().splitlines() if log.exists() else []


def test_the_command_forwards_the_host_socket_and_never_asks():
    assert ssh_command(["ssh"], "devbox", Path("/h/devbox.sock"), "/home/me/.pewch/pewch.sock") == [
        "ssh", "-N",
        "-o", "BatchMode=yes",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "StreamLocalBindUnlink=yes",
        "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=3",
        "-o", "ConnectTimeout=15",
        "-o", "ControlMaster=no",
        "-o", "ControlPath=none",
        "-L", "/h/devbox.sock:/home/me/.pewch/pewch.sock",
        "devbox",
    ]  # fmt: skip


async def test_a_host_in_the_remotes_folder_gets_a_connection(folders):
    (folders / "remotes" / "devbox").write_text("/home/me/.pewch/pewch.sock\n")
    keeper = Connections(folders / "remotes", folders / "hosts", FAKE_SSH)
    task = asyncio.create_task(keeper.run())
    await until(lambda: up(folders, "devbox"), "the connection")
    assert starts(folders)[0].endswith(
        f"-L {folders}/hosts/devbox.sock:/home/me/.pewch/pewch.sock devbox"
    )
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await until(lambda: not up(folders, "devbox"), "the end of the connection")


async def test_a_lost_connection_starts_again(folders):
    (folders / "remotes" / "devbox").write_text("/home/me/.pewch/pewch.sock\n")
    keeper = Connections(folders / "remotes", folders / "hosts", FAKE_SSH)
    task = asyncio.create_task(keeper.run())
    await until(lambda: up(folders, "devbox"), "the connection")
    (folders / "drop").write_text("")
    await until(lambda: len(starts(folders)) >= 3, "two more tries")
    (folders / "drop").unlink()
    await until(lambda: up(folders, "devbox"), "the connection again")
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_a_host_that_leaves_the_folder_loses_its_connection(folders):
    (folders / "remotes" / "devbox").write_text("/home/me/.pewch/pewch.sock\n")
    keeper = Connections(folders / "remotes", folders / "hosts", FAKE_SSH)
    task = asyncio.create_task(keeper.run())
    await until(lambda: up(folders, "devbox"), "the connection")
    (folders / "remotes" / "devbox").unlink()
    await until(lambda: not up(folders, "devbox"), "the end of the connection")
    assert len(starts(folders)) == 1
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_the_wait_doubles_and_stops_growing(folders, monkeypatch):
    waits = []

    async def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 10:
            raise asyncio.CancelledError

    (folders / "drop").write_text("")
    monkeypatch.setattr(connections, "FIRST_WAIT_S", 1.0)
    keeper = Connections(folders / "remotes", folders / "hosts", FAKE_SSH)
    monkeypatch.setattr(connections.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await keeper._keep("devbox", "/r.sock")
    assert waits == [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 64.0, 120.0, 120.0, 120.0]
