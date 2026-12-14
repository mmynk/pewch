"""The chat page on a hub that reaches a second tracker, "far", through its hosts folder."""

import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import expect
from support import make_app

from tracker.hosts import Hosts
from tracker.store import Store


@pytest.fixture
async def far(tmp_path):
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
async def site(store, tmp_path, far):
    app, chat = make_app(store, tmp_path, hosts=Hosts(tmp_path / "hosts", "hub"))
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    yield f"http://127.0.0.1:{server.port}"
    await chat.close(keep=False)
    await server.close()


async def test_each_host_shows_its_chats_in_its_own_section(page, store, far):
    store.create_chat("c1", title="near chat")
    far.create_chat("f1", title="far chat")
    await page.goto("/chat")
    await expect(page.locator("#here")).to_have_text("Chats on hub")
    await expect(page.locator("#chats li .title")).to_have_text(["near chat"])
    await expect(page.locator("#far h2")).to_have_text(["Chats on far"])
    await expect(page.locator("#far li .title")).to_have_text(["far chat"])


async def test_a_host_that_does_not_answer_says_so(page, store, tmp_path):
    store.create_chat("c1", title="near chat")
    (tmp_path / "hosts" / "far.sock").unlink()

    async def hang_up(reader, writer):
        writer.close()

    mute = await asyncio.start_unix_server(hang_up, str(tmp_path / "hosts" / "far.sock"))
    await page.goto("/chat")
    await expect(page.locator("#chats li .title")).to_have_text(["near chat"])
    await expect(page.locator("#far .far-error")).to_have_text(
        "Cannot reach far: the tracker on far does not answer"
    )
    mute.close()


async def test_a_chat_on_another_host_opens_and_answers_live(page, store, far):
    far.create_chat("f1", title="far chat")
    await page.goto("/chat")
    await page.click("#far li")
    await expect(page).to_have_url("/chat#far/f1")
    await page.fill("#text", "hello")
    await page.press("#text", "Enter")
    await expect(page.locator(".msg.assistant")).to_have_text("new 1: hello")
    await expect(page.locator("#far li.on .title")).to_have_text("far chat")
    assert ([m["text"] for m in far.chat_messages("f1")], store.chats()) == (
        ["hello", "Read /x/note.txt", "new 1: hello"],
        [],
    )
    await page.reload()
    await expect(page.locator(".msg.assistant")).to_have_text("new 1: hello")
