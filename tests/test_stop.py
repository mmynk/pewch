"""A real hub and a real second server, as separate processes: a stop stays fast while a page
follows the events of the hub and of the other host."""

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

STOP_LIMIT_S = 2.0


def start(home: Path, *args: str) -> subprocess.Popen[bytes]:
    env = {**os.environ, "PEWCH_HOME": str(home)}
    return subprocess.Popen(
        [sys.executable, "-m", "pewch", "--chat-cwd", str(home), *args],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def wait_for(path: Path) -> None:
    for _ in range(200):
        if path.is_socket():
            return
        time.sleep(0.05)
    raise AssertionError(f"{path} never showed")


def follow(sock: Path, path: str) -> socket.socket:
    """Opens an event stream and reads its first event."""
    client = socket.socket(socket.AF_UNIX)
    client.settimeout(5)
    client.connect(str(sock))
    client.sendall(f"GET {path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
    seen = b""
    while b"event: boot" not in seen:
        seen += client.recv(4096)
    return client


@pytest.fixture
def servers(tmp_path):
    (tmp_path / "hub" / "hosts").mkdir(parents=True)
    (tmp_path / "far").mkdir()
    far = start(tmp_path / "far", "--socket", str(tmp_path / "hub" / "hosts" / "far.sock"))
    hub = start(tmp_path / "hub")
    wait_for(tmp_path / "hub" / "pewch.sock")
    wait_for(tmp_path / "hub" / "hosts" / "far.sock")
    yield hub, tmp_path / "hub" / "pewch.sock"
    for proc in (hub, far):
        proc.kill()
        proc.wait()


def test_the_hub_stops_at_once_while_pages_follow_it_and_another_host(servers):
    hub, sock = servers
    streams = [follow(sock, "/api/events"), follow(sock, "/h/far/api/events")]
    began = time.monotonic()
    hub.send_signal(signal.SIGTERM)
    hub.wait(15)
    took = time.monotonic() - began
    for stream in streams:
        stream.close()
    assert took < STOP_LIMIT_S, f"the stop took {took:.1f} s"
