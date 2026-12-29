import asyncio
import json
import os
import sys

import pytest

from pewch.system import tailscale
from pewch.system.tailscale import Owner, owner_login

STATUS = {
    "Self": {"UserID": 12, "DNSName": "mac.tail1234.ts.net."},
    "User": {"11": {"LoginName": "you@example.com"}, "12": {"LoginName": "Me@example.com"}},
}


def test_the_owner_is_the_user_of_this_machine_and_a_tagged_one_has_none():
    assert owner_login(json.dumps(STATUS)) == "me@example.com"
    tagged = {**STATUS, "Self": {"UserID": 12, "Tags": ["tag:server"]}}
    assert owner_login(json.dumps(tagged)) == ""
    assert owner_login('{"Self": null}') == ""
    assert owner_login("not json") == ""


def fake_tailscale(tmp_path, then):
    """A command that counts its calls, fails unless asked as the real one must be, and then
    runs `then`."""
    script = tmp_path / "tailscale.py"
    script.write_text(
        "import os, sys, time\n"
        f"open({str(tmp_path / 'calls')!r}, 'a').write(f'{{os.getpid()}}\\n')\n"
        "assert sys.argv[1:] == ['status', '--json']\n"
        "assert os.environ['TAILSCALE_BE_CLI'] == '1'\n" + then
    )
    return [sys.executable, str(script)]


def calls(tmp_path):
    return (tmp_path / "calls").read_text().split()


async def test_the_owner_is_asked_once_for_many_requests(tmp_path):
    owner = Owner(fake_tailscale(tmp_path, f"print({json.dumps(STATUS)!r})"))
    assert await asyncio.gather(owner(), owner()) == ["me@example.com"] * 2
    assert await owner() == "me@example.com"
    assert len(calls(tmp_path)) == 1


async def test_a_failed_answer_is_kept_too(tmp_path):
    owner = Owner(fake_tailscale(tmp_path, "sys.exit(1)"))
    assert [await owner(), await owner()] == ["", ""]
    assert len(calls(tmp_path)) == 1


async def test_an_old_answer_is_asked_again(tmp_path, monkeypatch):
    monkeypatch.setattr(tailscale, "KEEP_S", 0.0)
    owner = Owner(fake_tailscale(tmp_path, f"print({json.dumps(STATUS)!r})"))
    await owner()
    await owner()
    assert len(calls(tmp_path)) == 2


async def test_a_tailscale_that_does_not_answer_is_ended(tmp_path, monkeypatch):
    monkeypatch.setattr(tailscale, "TIMEOUT_S", 2.0)
    owner = Owner(fake_tailscale(tmp_path, "time.sleep(60)"))
    assert await asyncio.wait_for(owner(), 20) == ""
    with pytest.raises(ProcessLookupError):
        os.kill(int(calls(tmp_path)[0]), 0)


async def test_a_machine_without_tailscale_has_no_owner():
    assert await Owner(["/nonexistent/tailscale"])() == ""
