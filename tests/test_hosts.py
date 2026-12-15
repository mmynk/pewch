import asyncio
import socket

import pytest
from aiohttp import web
from support import make_app
from yarl import URL

from pewch.hosts import hub as hub_mod
from pewch.hosts.hub import Hosts
from pewch.store import Store
from pewch.web.app import HOSTS


@pytest.fixture
async def far(tmp_path):
    """The store of a second pewch server, whose socket shows in the hosts folder as "far"."""
    (tmp_path / "far").mkdir()
    store = Store(":memory:")
    app, chat = make_app(store, tmp_path / "far")
    runner = web.AppRunner(app)
    await runner.setup()
    (tmp_path / "hosts").mkdir()
    await web.UnixSite(runner, str(tmp_path / "hosts" / "far.sock")).start()
    yield store
    await chat.close(keep=False)
    await runner.cleanup()
    store.close()


@pytest.fixture
async def hub(aiohttp_client, store, tmp_path, far):
    app, chat = make_app(store, tmp_path, hosts=Hosts(tmp_path / "hosts", "hub"))
    yield await aiohttp_client(app)
    await chat.close(keep=False)


async def test_a_request_to_a_host_reaches_its_server(hub, store, far):
    assert await (await hub.get("/api/hosts")).json() == {"name": "hub", "hosts": ["far"]}
    created = await hub.post("/h/far/api/chats", json={})
    assert created.status == 201
    chat_id = (await created.json())["id"]
    far.add_chat_message(chat_id, "user", "one")
    far.add_chat_message(chat_id, "assistant", "two")
    first = far.chat_messages(chat_id)[0]["id"]
    body = await (await hub.get(f"/h/far/api/chats/{chat_id}?after={first}")).json()
    assert [m["text"] for m in body["messages"]] == ["two"]
    assert store.chats() == []


async def test_the_event_stream_of_a_host_comes_through_live(hub, far):
    resp = await hub.get("/h/far/api/events")
    assert resp.headers["Content-Type"] == "text/event-stream"
    async with asyncio.timeout(5):
        assert (await resp.content.readuntil(b"\n\n")).startswith(b"event: boot")
        await resp.content.readuntil(b"\n\n")
        far.create_chat("c1")
        line = await resp.content.readuntil(b"\n\n")
    assert line == f"event: version\ndata: {far.version}\n\n".encode()
    resp.close()


async def test_closing_the_hosts_ends_a_stream_that_waits_on_a_host(hub, far):
    resp = await hub.get("/h/far/api/events")
    async with asyncio.timeout(5):
        await resp.content.readuntil(b"\n\n")
    hub.server.app[HOSTS].close()
    async with asyncio.timeout(2):
        assert await resp.content.read() in (b"", b"event: version\ndata: 0\n\n")


async def test_a_host_whose_forward_ended_goes_away(hub, tmp_path):
    left = tmp_path / "hosts" / "gone.sock"
    with socket.socket(socket.AF_UNIX) as s:
        s.bind(str(left))
    assert (await (await hub.get("/api/hosts")).json())["hosts"] == ["far"]
    assert not left.exists()


async def test_only_the_api_of_a_known_host_is_reachable(hub):
    assert (await hub.get("/h/nobody/api/chats")).status == 404
    assert (await hub.get(URL("/h/far/api/%2e%2e/docs", encoded=True))).status == 404


async def test_the_page_hears_when_a_host_comes_and_goes(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(hub_mod, "SCAN_S", 0.05)
    resp = await hub.get("/api/events")

    async def wait_for(event):
        while await resp.content.readuntil(b"\n\n") != event:
            pass

    other = tmp_path / "hosts" / "other.sock"
    async with asyncio.timeout(5):
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(str(other))
            s.listen()
            await wait_for(b'event: hosts\ndata: ["far", "other"]\n\n')
        await wait_for(b'event: hosts\ndata: ["far"]\n\n')
    assert not other.exists()
    resp.close()


async def test_a_named_host_without_a_connection_shows_and_answers_502(
    aiohttp_client, store, tmp_path
):
    (tmp_path / "remotes").mkdir()
    (tmp_path / "remotes" / "devbox").write_text("/home/me/.pewch/pewch.sock\n")
    (tmp_path / "remotes" / "Bad.Name").write_text("/x.sock\n")
    (tmp_path / "remotes" / "relative").write_text("x.sock\n")
    (tmp_path / "hosts").mkdir(exist_ok=True)
    hosts = Hosts(tmp_path / "hosts", "hub", tmp_path / "remotes")
    app, chat = make_app(store, tmp_path, hosts=hosts)
    client = await aiohttp_client(app)
    assert (await (await client.get("/api/hosts")).json())["hosts"] == ["devbox"]
    assert hosts.states() == [("devbox", False)]
    reply = await client.get("/h/devbox/api/chats")
    assert (reply.status, await reply.text()) == (502, "no ssh connection to devbox yet")
    await chat.close(keep=False)
