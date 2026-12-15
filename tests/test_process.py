import os
import select
import subprocess

import pytest

from pewch.system import process


@pytest.fixture(params=["os", "syscall"])
def which(request, monkeypatch):
    if request.param == "syscall":
        monkeypatch.delattr(os, "pidfd_open", raising=False)
    return request.param


def test_the_fd_turns_readable_when_the_process_exits(which):
    child = subprocess.Popen(["sleep", "0.3"])
    fd = process.pidfd_open(child.pid)
    try:
        assert select.select([fd], [], [], 0)[0] == []
        assert select.select([fd], [], [], 5)[0] == [fd]
    finally:
        os.close(fd)
        child.wait()


def test_a_process_that_is_gone_is_a_lookup_error(which):
    child = subprocess.Popen(["true"])
    child.wait()
    with pytest.raises(ProcessLookupError):
        process.pidfd_open(child.pid)
