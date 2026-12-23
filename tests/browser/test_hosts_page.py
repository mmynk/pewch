"""The chat page on a hub that reaches a second pewch server, "far", through its hosts folder."""

import asyncio
import re

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import expect
from support import make_app

from pewch.hosts.hub import Hosts
from pewch.store import Store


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
    app, chat = make_app(store, tmp_path, hosts=Hosts(tmp_path / "hosts", ""))
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    yield f"http://127.0.0.1:{server.port}"
    await chat.close(keep=False)
    await server.close()


async def test_each_host_shows_its_chats_in_its_own_section(page, store, far):
    store.create_chat("c1", title="near chat")
    far.create_chat("f1", title="far chat")
    await page.goto("/chat")
    await expect(page.locator("#here")).to_have_text("Chats here")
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
        "Cannot reach far: pewch on far does not answer"
    )
    mute.close()


async def test_a_chat_on_another_host_opens_and_answers_live(page, store, far):
    far.create_chat("f1", title="far chat")
    await page.goto("/chat")
    await page.click("#far li")
    await expect(page).to_have_url("/chat#far/f1")
    await page.fill("#text", "hello")
    await page.press("#text", "Enter")
    await expect(page.locator(".msg.assistant:not(.draft)")).to_have_text("new 1: hello")
    await expect(page.locator("#far li.on .title")).to_have_text("far chat")
    assert ([m["text"] for m in far.chat_messages("f1")], store.chats()) == (
        ["hello", "Read /x/note.txt", "new 1: hello"],
        [],
    )
    await page.reload()
    await expect(page.locator(".msg.assistant")).to_have_text("new 1: hello")


@pytest.mark.parametrize("reached", [True, False])
async def test_an_older_host_gets_one_try_and_then_a_look_at_the_chat(page, far, reached):
    far.create_chat("f1", title="far chat")
    posts = []

    async def older(route):
        body = await (await route.fetch()).json()
        del body["drops_repeats"]
        await route.fulfill(json=body)

    async def lose_the_answer(route):
        posts.append(route.request.post_data_json)
        if reached:
            await route.fetch()
        await route.abort()

    await page.route("**/h/far/api/chats", older)
    await page.route("**/messages", lose_the_answer)
    await page.goto("/chat")
    await page.click("#far li")
    await expect(page.locator("#state")).to_have_text("New session")
    await page.fill("#text", "hello")
    await page.press("#text", "Enter")
    if reached:
        await expect(page.locator(".msg.assistant:not(.draft)")).to_have_text("new 1: hello")
        await expect(page.locator("#outbox .msg")).to_have_count(0)
    else:
        await expect(page.locator("#outbox .note")).to_have_text("Not confirmed")
    assert len(posts) == 1


async def test_a_new_chat_starts_on_the_host_picked_in_the_message_box(page, store, far):
    await page.goto("/chat")
    await expect(page.locator("#far h2")).to_have_text(["Chats on far"])
    await page.click("#new")
    await expect(page.locator("#host option")).to_have_text(["here", "on far"])
    await page.select_option("#host", "far")
    await expect(page.locator("#cwd")).to_contain_text("New chats on far read in ")
    await page.fill("#text", "hello")
    await page.press("#text", "Enter")
    await expect(page.locator(".msg.assistant")).to_have_text("new 1: hello")
    [chat] = far.chats()
    await expect(page).to_have_url(f"/chat#far/{chat['id']}")
    await expect(page.locator("#host")).to_be_hidden()
    assert store.chats() == []


async def test_the_plus_next_to_a_host_starts_a_chat_there(page, store, far):
    await page.goto("/chat")
    await page.click("#far h2 button.add")
    await expect(page.locator("#host")).to_have_value("far")
    await page.click("#new-here")
    await expect(page.locator("#host")).to_have_value("")
    await page.reload()
    await page.click("#new")
    await expect(page.locator("#host")).to_have_value("")


async def test_a_host_that_hangs_holds_up_no_other_list(page, store, far, tmp_path):
    store.create_chat("c1", title="near chat")
    far.create_chat("f1", title="far chat")
    held = []

    async def hang(reader, writer):
        held.append(writer)
        await reader.read()

    slow = await asyncio.start_unix_server(hang, str(tmp_path / "hosts" / "slow.sock"))
    await page.goto("/chat")
    await expect(page.locator("#chats li .title")).to_have_text(["near chat"], timeout=2000)
    await expect(page.locator("#far li .title")).to_have_text(["far chat"], timeout=2000)
    await expect(page.locator("#far .far-error")).to_have_text(
        "Cannot reach slow: no answer in 5 s", timeout=9000
    )
    for writer in held:
        writer.close()
    slow.close()


async def test_a_chat_on_another_host_can_be_deleted(page, store, far):
    far.create_chat("f1", title="far chat")
    await page.goto("/chat")
    await page.hover("#far li")
    await page.click("#far li .del")
    await expect(page.locator("#far li")).to_have_count(0)
    assert far.chats() == []


async def test_a_folder_card_on_another_host_starts_the_chat_there(page, store, far, tmp_path):
    for name in ("old", "new"):
        (tmp_path / name).mkdir()
        far.create_chat(name, cwd=str(tmp_path / name))
    far._db.execute("UPDATE chats SET updated_at = '2026-01-02T00:00:00+00:00' WHERE id = 'old'")
    store.create_chat("near", cwd=str(tmp_path))
    store._db.execute("UPDATE chats SET updated_at = '2026-01-01T00:00:00+00:00'")
    await page.goto("/chat")
    await expect(page.locator("#setups .setup:not(.other)")).to_have_text(
        [
            re.compile(r"^new · far"),
            re.compile(r"^old · far"),
            re.compile(f"^{tmp_path.name}Claude"),
        ]
    )
    await page.click("#setups .setup >> text=old")
    await page.fill("#text", "WHERE")
    await page.press("#text", "Enter")
    await expect(page.locator(".msg.assistant")).to_have_text(f"new 1: {tmp_path / 'old'}")
    assert [c["id"] for c in store.chats()] == ["near"]


async def test_the_plus_next_to_a_host_shows_only_that_hosts_folders(page, store, far, tmp_path):
    for name, where in (("near", store), ("away", far)):
        (tmp_path / name).mkdir()
        where.create_chat(name, cwd=str(tmp_path / name))
    far._db.execute("UPDATE chats SET updated_at = '2026-01-01T00:00:00+00:00'")
    await page.goto("/chat")
    names = page.locator("#setups .setup:not(.other) .name")
    await expect(names).to_have_text(["near", "away · far"])
    await page.click("#far h2 button.add")
    await expect(names).to_have_text(["away · far"])
    await page.select_option("#host", "")
    await expect(names).to_have_text(["near"])
    await page.click("#new")
    await expect(names).to_have_count(2)


async def test_the_picker_lists_the_folders_of_the_chosen_host(page, tmp_path):
    (tmp_path / "far" / "only-far").mkdir()
    await page.goto("/chat")
    await page.click("#setups .setup.other")
    await page.click("#picker-hosts >> text=far")
    await expect(page.locator("#picker-hosts .on")).to_have_text("far")
    await expect(page.locator("#host")).to_have_value("far")
    await page.fill("#picker-find", f"{tmp_path}/far/")
    await page.click("#picker-list .row >> text=only-far")
    await page.click("#picker-use")
    await expect(page.locator("#cwd")).to_have_text(
        f"New chats on far read in {tmp_path}/far/only-far"
    )
    await page.fill("#text", "WHERE")
    await page.press("#text", "Enter")
    await expect(page.locator(".msg.assistant")).to_have_text(f"new 1: {tmp_path}/far/only-far")


async def test_search_finds_chats_on_each_host_and_opens_one(page, store, far):
    store.create_chat("c1", title="near chat")
    store.add_chat_message("c1", "user", "plan the <b>holiday</b> forecast")
    far.create_chat("f1", title="far chat")
    far.add_chat_message("f1", "assistant", "the holidays are in")
    far.create_chat("f2", title="another")
    await page.goto("/chat")
    await expect(page.locator("#far li")).to_have_count(2)
    await page.fill("#search", "holi")
    await expect(page.locator("#found h2")).to_have_text(["Chats on this host", "Chats on far"])
    await expect(page.locator("#found .title")).to_have_text(["near chat", "far chat"])
    await expect(page.locator("#found .hit")).to_have_text(
        ["plan the <b>holiday</b> forecast", "the holidays are in"]
    )
    await expect(page.locator("#found mark")).to_have_text(["holiday", "holidays"])
    await expect(page.locator("#lists")).to_be_hidden()
    await page.click("#found li >> text=far chat")
    await expect(page).to_have_url("/chat#far/f1")
    await expect(page.locator(".msg.assistant")).to_have_text("the holidays are in")
    await expect(page.locator("#found li.on .title")).to_have_text("far chat")
    await page.press("#search", "Escape")
    await expect(page.locator("#lists")).to_be_visible()
    await expect(page.locator("#found")).to_be_hidden()


async def test_a_host_that_cannot_search_says_so_beside_the_other_results(page, store, far):
    store.create_chat("c1", title="near chat")
    await page.route("**/h/far/api/search*", lambda r: r.fulfill(status=502, body="far is away"))
    await page.goto("/chat")
    await expect(page.locator("#far h2")).to_have_count(1)
    await page.fill("#search", "near")
    await expect(page.locator("#found .title")).to_have_text(["near chat"])
    await expect(page.locator("#found p")).to_have_text("Cannot search far: far is away")
    await page.fill("#search", "nothing")
    await expect(page.locator("#found p").first).to_have_text("No chat matches.")
