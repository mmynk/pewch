import os
import select
import subprocess
import sys

import pytest

from pewch.system import process


@pytest.fixture(params=["os", "syscall"])
def which(request, monkeypatch):
    if request.param == "syscall":
        monkeypatch.delattr(os, "pidfd_open", raising=False)
    return request.param


def test_the_fd_turns_readable_when_the_process_exits(which):
    child = subprocess.Popen(["sleep", "0.3"])
    fd = process.ExitWatch(child.pid)
    try:
        assert select.select([fd], [], [], 0)[0] == []
        assert select.select([fd], [], [], 5)[0] == [fd]
    finally:
        fd.close()
        child.wait()


def test_a_process_that_is_gone_is_a_lookup_error(which):
    child = subprocess.Popen(["true"])
    child.wait()
    with pytest.raises(ProcessLookupError):
        process.ExitWatch(child.pid)


def test_the_arguments_keep_spaces_and_a_gone_process_is_an_error():
    argv = ["sh", "-c", "echo up; read x; exit 0", "a folder/with spaces", ""]
    child = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    child.stdout.readline()
    try:
        assert process.arguments(child.pid) == [a.encode() for a in argv]
    finally:
        child.communicate(b"\n")
    with pytest.raises(OSError):
        process.arguments(child.pid)


def test_the_mac_layout_gives_the_arguments_and_not_the_environment():
    count = (3).to_bytes(4, sys.byteorder)
    data = count + b"/bin/sh\0\0\0\0sh\0-c\0/a b\0HOME=/Users/me\0"
    assert process.parse_procargs2(data) == [b"sh", b"-c", b"/a b"]
