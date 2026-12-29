import asyncio
import re
from datetime import UTC, datetime, timedelta

from playwright.async_api import async_playwright, expect

LOG = "#log"


async def send(page, text):
    await page.fill("#text", text)
    await page.press("#text", "Enter")


async def test_an_answer_shows_live_and_the_working_line_clears(page):
    await page.goto("/chat")
    await send(page, "hello")
    await expect(page.locator(".msg.assistant")).to_have_text("new 1: hello")
    await expect(page.locator("#working")).to_have_count(0)


async def test_a_send_whose_answer_is_lost_repeats_by_itself_and_shows_once(page, store):
    store.create_chat("c1")
    await page.goto("/chat#c1")
    release = asyncio.Event()
    posts = []

    async def lose_the_first_answer(route):
        posts.append(route.request.post_data_json)
        if len(posts) == 1:
            await release.wait()
            await route.fetch()
            await route.abort()
        else:
            await route.continue_()

    await page.route("**/messages", lose_the_first_answer)
    await send(page, "hello")
    await expect(page.locator("#outbox .note")).to_have_text("Sending…")
    await expect(page.locator("#text")).to_have_value("")
    await page.press("#text", "Enter")
    await send(page, "second")
    assert len(posts) == 1
    release.set()
    await expect(page.locator(".msg.assistant:not(.draft)").last).to_contain_text("second")
    await expect(page.locator(".msg.user")).to_have_text(["hello", "second"])
    await expect(page.locator("#banner")).to_be_hidden()
    assert [p["text"] for p in posts] == ["hello", "hello", "second"]
    assert posts[0]["id"] == posts[1]["id"] != posts[2]["id"]


async def tunnel_login(context):
    """A tunnel login in front of the site. Loading a page signs in again."""
    login = {"on": True}

    async def gate(route):
        request = route.request
        if request.is_navigation_request():
            login["on"] = True
        if login["on"]:
            await route.continue_()
        elif request.method == "GET":
            await route.fulfill(status=302, headers={"Location": "https://login.invalid/"})
        else:
            page = "<!DOCTYPE html><h1>Access Required</h1>"
            await route.fulfill(status=403, content_type="text/html; charset=UTF-8", body=page)

    await context.route("**/*", gate)
    return login


async def test_a_send_after_the_login_ended_signs_in_and_arrives_once(page, store):
    store.create_chat("c1")
    login = await tunnel_login(page.context)
    await page.goto("/chat#c1")
    await expect(page.locator("#state")).to_have_text("New session")
    login["on"] = False
    await send(page, "hello")
    await expect(page.locator(".msg.assistant")).to_have_text("new 1: hello")
    await expect(page.locator(".msg.user")).to_have_text(["hello"])
    await expect(page.locator("#banner")).to_be_hidden()


async def test_an_ended_login_keeps_a_draft_and_offers_a_sign_in_tab(page, store):
    store.create_chat("c1")
    login = await tunnel_login(page.context)
    await page.goto("/chat#c1")
    await expect(page.locator("#state")).to_have_text("New session")
    await page.fill("#text", "half a thought")
    login["on"] = False
    await page.evaluate("window.dispatchEvent(new Event('online'))")
    await expect(page.locator("#banner")).to_contain_text("Your sign-in ended.")
    async with page.context.expect_page():
        await page.click("#banner a")
    await page.evaluate("window.dispatchEvent(new Event('online'))")
    await expect(page.locator("#banner")).to_be_hidden()
    await expect(page.locator("#text")).to_have_value("half a thought")


async def test_the_first_message_shows_while_a_slow_link_makes_the_chat(page):
    await page.goto("/chat")
    release = asyncio.Event()

    async def slow(route):
        if route.request.method == "POST":
            await release.wait()
        await route.continue_()

    await page.route("**/api/chats", slow)
    await send(page, "hello")
    await expect(page.locator("#outbox .msg")).to_contain_text("hello")
    await expect(page.locator("#outbox .msg")).to_be_visible()
    release.set()
    await expect(page.locator(".msg.assistant")).to_have_text("new 1: hello")
    await expect(page.locator(".msg.user")).to_have_count(1)
    await expect(page.locator("#empty")).to_be_hidden()


async def test_a_failed_send_returns_to_an_empty_box_and_never_mixes_with_new_text(page, store):
    store.create_chat("c1")
    await page.goto("/chat#c1")
    await expect(page.locator("#state")).to_have_text("New session")
    release = asyncio.Event()

    async def refuse(route):
        await release.wait()
        await route.fulfill(status=409, body="it is stopping")

    await page.route("**/messages", refuse)
    await send(page, "first")
    await page.fill("#text", "newer words")
    release.set()
    await expect(page.locator("#outbox .note")).to_have_text("Not sent")
    await expect(page.locator("#text")).to_have_value("newer words")
    await page.fill("#text", "")
    await page.click("#outbox button:has-text('Try again')")
    await expect(page.locator("#text")).to_have_value("first")
    await expect(page.locator("#outbox .msg")).to_have_count(0)
    await expect(page.locator("#banner")).to_have_text("it is stopping")
    await page.unroute("**/messages")
    await page.press("#text", "Enter")
    await expect(page.locator(".msg.assistant")).to_have_text("new 1: first")


async def test_esc_takes_back_a_message_that_has_no_answer_yet(page):
    await page.goto("/chat")
    await send(page, "HUSH what is a word?")
    await expect(page.locator(".msg.user")).to_have_text("HUSH what is a word?")
    await page.press("#text", "Escape")
    await expect(page.locator(".msg.user")).to_have_count(0)
    await expect(page.locator("#text")).to_have_value("HUSH what is a word?")


async def test_a_long_chat_loads_older_pages_and_keeps_the_place(page, store):
    store.create_chat("c1")
    for n in range(1, 401):
        store.add_chat_message("c1", "user" if n % 2 else "assistant", f"message {n}")
    await page.goto("/chat#c1")
    messages = page.locator(f"{LOG} .say")
    await expect(messages).to_have_count(150)
    await expect(messages.first).to_have_text("message 251")
    place = await page.evaluate(
        """() => {
          const log = document.querySelector("#log");
          log.scrollTop = 0;
          return document.querySelector("#log .say").getBoundingClientRect().top;
        }"""
    )
    await expect(messages).to_have_count(300)
    moved = await page.evaluate(
        """() => [...document.querySelectorAll("#log .say")]
          .find((el) => el.textContent === "message 251").getBoundingClientRect().top"""
    )
    assert abs(moved - place) <= 1


async def test_a_host_with_no_other_host_shows_no_host_picker(page):
    await page.goto("/chat")
    await expect(page.locator("#agent")).to_be_visible()
    await expect(page.locator("#host")).to_be_hidden()
    await expect(page.locator("#new-here")).to_be_hidden()


async def test_a_new_chat_runs_the_picked_agent(page):
    await page.goto("/chat")
    await page.select_option("#agent", "codex")
    await expect(page.locator("#text")).to_have_attribute("placeholder", "Message Codex")
    await send(page, "TOOL hello")
    await expect(page.locator("#working")).to_have_text("Codex is working")
    await expect(page.locator(".msg.assistant")).to_have_text("turn 1: TOOL hello")
    await expect(page.locator("#cwd")).to_contain_text("Codex reads in ")
    await expect(page.locator("#chats .when")).to_contain_text("Codex · ")
    await expect(page.locator("#agent")).to_be_hidden()
    await page.click("#new")
    await expect(page.locator("#agent")).to_be_visible()
    await expect(page.locator("#agent")).to_have_value("codex")
    await expect(page.locator("#chats li")).to_have_count(1)


async def test_a_new_chat_works_in_the_folder_of_the_last_open_chat(page, store, tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    store.create_chat("c1", cwd=str(folder))
    await page.goto("/chat#c1")
    await expect(page.locator("#cwd")).to_have_text(f"Claude reads in {folder}")
    await page.click("#new")
    await expect(page).not_to_have_url("/chat#c1")
    await send(page, "WHERE")
    await expect(page.locator(".msg.assistant")).to_have_text(f"new 1: {folder}")


async def test_a_folder_card_starts_the_next_chat_in_that_folder(page, store, tmp_path):
    for name, chats in (("old", ["c1"]), ("new", ["c2", "c3"])):
        (tmp_path / name).mkdir()
        for chat_id in chats:
            store.create_chat(chat_id, cwd=str(tmp_path / name))
    day = "UPDATE chats SET updated_at = ? WHERE id = ?"
    store._db.execute(day, ("2026-01-01T00:00:00+00:00", "c1"))
    store._db.execute(day, ("2026-01-02T00:00:00+00:00", "c2"))
    store._db.execute(day, ("2026-01-03T00:00:00+00:00", "c3"))
    await page.goto("/chat")
    cards = page.locator("#setups .setup:not(.other) .name")
    await expect(cards).to_have_text(["new", "old"])
    await page.click("#setups .setup >> text=old")
    await expect(page.locator("#setups .setup.on .name")).to_have_text("old")
    await expect(page.locator("#cwd")).to_have_text(f"New chats read in {tmp_path / 'old'}")
    await send(page, "WHERE")
    await expect(page.locator(".msg.assistant")).to_have_text(f"new 1: {tmp_path / 'old'}")
    await expect(page.locator("#empty")).to_be_hidden()


async def test_the_copy_button_copies_the_markdown(page, store):
    store.create_chat("c1")
    store.add_chat_message("c1", "assistant", "**Done**, see `a.py`")
    await page.goto("/chat#c1")
    await page.hover(".msg.assistant")
    await page.click(".msg-actions .copy")
    await expect(page.locator(".msg-actions .copy")).to_have_class("copy done")
    assert await page.evaluate("navigator.clipboard.readText()") == "**Done**, see `a.py`"


async def test_reply_quotes_the_message_after_the_draft(page, store):
    store.create_chat("c1")
    store.add_chat_message("c1", "assistant", "First line\n\n- Second")
    await page.goto("/chat#c1")
    await page.fill("#text", "hi")
    await page.hover(".msg.assistant")
    await page.click(".msg-actions .reply")
    await expect(page.locator("#text")).to_have_value("hi\n\n> First line\n>\n> - Second\n\n")
    await expect(page.locator("#text")).to_be_focused()


async def test_reply_quotes_only_the_selected_words(page, store):
    store.create_chat("c1")
    store.add_chat_message("c1", "assistant", "keep this part and not that one")
    await page.goto("/chat#c1")
    await page.evaluate(
        """() => {
          const text = document.querySelector(".msg.assistant p").firstChild;
          const range = document.createRange();
          range.setStart(text, 5);
          range.setEnd(text, 14);
          getSelection().removeAllRanges();
          getSelection().addRange(range);
        }"""
    )
    await page.hover(".msg.assistant")
    await page.click(".msg-actions .reply")
    await expect(page.locator("#text")).to_have_value("> this part\n\n")


async def test_a_stream_that_goes_quiet_is_opened_again(page):
    await page.goto("/chat")
    async with page.expect_request("**/api/events"):
        await page.evaluate(
            """() => {
              const now = Date.now;
              Date.now = () => now() + 120000;
              window.dispatchEvent(new Event("focus"));
            }"""
        )


# Records each node the page adds, removes or gives new text, and marks the drawn messages so
# a later check can tell whether they were kept. An attribute set to its own value is cheap,
# so the record leaves attributes out.
WATCH = """() => {
  window.changes = [];
  const name = (r) => r.target.id || r.target.className;
  new MutationObserver((records) => window.changes.push(...records.map(name)))
    .observe(document.body, { childList: true, subtree: true, characterData: true });
  for (const el of document.querySelectorAll("#msgs > *")) el.kept = true;
}"""


async def test_an_update_with_no_change_leaves_the_page_alone(page):
    await page.goto("/chat")
    await send(page, "HUSH hello")
    await expect(page.locator("#working")).to_be_visible()
    await expect(page.locator("#state")).to_have_text("")
    await page.evaluate(WATCH)
    await page.evaluate("refresh()")
    await page.evaluate("refresh()")
    assert await page.evaluate("window.changes") == []


async def test_a_new_message_joins_the_open_run_and_keeps_the_drawn_ones(page, store):
    store.create_chat("c1")
    store.add_chat_message("c1", "user", "look")
    for n in range(3):
        store.add_chat_message("c1", "tool", f"Read a{n}.py")
    await page.goto("/chat#c1")
    await page.click("details.run summary")
    await page.evaluate(WATCH)
    store.add_chat_message("c1", "tool", "Read a3.py")
    store.add_chat_message("c1", "assistant", "seen")
    await page.evaluate("refresh()")
    await expect(page.locator("details.run .cnt")).to_have_text("4 steps")
    assert await page.evaluate("document.querySelector('details.run').open")
    assert await page.evaluate("document.querySelector('#msgs > *').kept") is True


async def test_back_at_the_bottom_a_long_chat_drops_its_older_pages(page, store):
    store.create_chat("c1")
    for n in range(1, 401):
        store.add_chat_message("c1", "user" if n % 2 else "assistant", f"message {n}")
    await page.goto("/chat#c1")
    messages = page.locator(f"{LOG} .say")
    await expect(messages).to_have_count(150)
    for count in (300, 400):
        await page.evaluate("document.querySelector('#log').scrollTop = 0")
        await expect(messages).to_have_count(count)
    await page.evaluate("(log => log.scrollTop = log.scrollHeight)(document.querySelector('#log'))")
    await expect(messages).to_have_count(150)
    await expect(messages.first).to_have_text("message 251")
    await expect(page.locator("#older")).to_be_visible()


async def test_an_empty_chat_goes_at_once_with_no_question_and_no_error(page, store):
    asked = []

    async def answer(dialog):
        asked.append(dialog.message)
        await dialog.dismiss()

    page.on("dialog", answer)
    store.create_chat("c1")
    await page.goto("/chat#c1")
    await expect(page.locator("#chats li")).to_have_count(1)
    await page.hover("#chats li")
    await page.click("#chats li .del")
    await expect(page.locator("#chats li")).to_have_count(0)
    await page.wait_for_timeout(300)
    assert (asked, await page.locator("#banner").is_hidden()) == ([], True)


async def test_a_chat_with_messages_asks_before_it_goes(page):
    asked = []

    async def answer(dialog):
        asked.append(dialog.message)
        await dialog.accept()

    page.on("dialog", answer)
    await page.goto("/chat")
    await send(page, "hello")
    await expect(page.locator(".msg.assistant")).to_have_text("new 1: hello")
    await page.hover("#chats li")
    await page.click("#chats li .del")
    await expect(page.locator("#chats li")).to_have_count(0)
    await page.wait_for_timeout(300)
    assert (len(asked), await page.locator("#banner").is_hidden()) == (1, True)


async def test_the_picker_opens_folders_and_works_in_the_open_one(page, tmp_path):
    (tmp_path / "work" / "apple" / "core").mkdir(parents=True)
    (tmp_path / "work" / "pear").mkdir()
    await page.goto("/chat")
    await page.click("#setups .setup.other")
    await expect(page.locator("#setups")).to_be_hidden()
    rows = page.locator("#picker-list .name")
    await page.fill("#picker-find", f"{tmp_path}/work/")
    await expect(rows).to_have_text(["apple", "pear"])
    await page.click("#picker-list .row >> text=apple")
    await expect(rows).to_have_text(["core"])
    await expect(page.locator("#picker-path .crumb").last).to_have_text("apple")
    await page.click("#picker-use")
    await expect(page.locator("#picker")).to_be_hidden()
    await expect(page.locator("#setups .setup.on .name")).to_have_text("apple")
    await send(page, "WHERE")
    await expect(page.locator(".msg.assistant")).to_have_text(f"new 1: {tmp_path}/work/apple")


async def test_the_picker_works_from_the_keyboard(page, tmp_path):
    (tmp_path / "work" / "apple").mkdir(parents=True)
    (tmp_path / "work" / "pear").mkdir()
    await page.goto("/chat")
    await page.click("#cwd")
    await page.fill("#picker-find", f"{tmp_path}/work/")
    await expect(page.locator("#picker-use")).to_have_text("Work in work")
    await page.type("#picker-find", "pe")
    await expect(page.locator("#picker-use")).to_have_text("Work in pear")
    await page.press("#picker-find", "Enter")
    await expect(page.locator("#picker-path .crumb").last).to_have_text("pear")
    await page.press("#picker-find", "Backspace")
    await expect(page.locator("#picker-use")).to_have_text("Work in work")
    await page.press("#picker-find", "ArrowDown")
    await page.press("#picker-find", "Enter")
    await expect(page.locator("#picker-path .crumb").last).to_have_text("apple")
    await page.press("#picker-find", "Enter")
    await expect(page.locator("#cwd")).to_have_text(f"New chats read in {tmp_path}/work/apple")


async def test_the_picker_finds_a_recent_folder_by_any_part_of_its_path(page, store, tmp_path):
    (tmp_path / "deep" / "my-tracker").mkdir(parents=True)
    (tmp_path / "side").mkdir()
    store.create_chat("c1", cwd=str(tmp_path / "deep" / "my-tracker"))
    await page.goto("/chat")
    await page.click("#setups .setup.other")
    await page.fill("#picker-find", f"{tmp_path}/side/")
    await expect(page.locator("#picker-list p")).to_have_text("No folders in here")
    await page.fill("#picker-find", "tracker")
    await page.click("#picker-list .row >> text=my-tracker")
    await expect(page.locator("#cwd")).to_have_text(f"New chats read in {tmp_path}/deep/my-tracker")


async def test_the_folder_box_completes_a_path_with_tab(page, store, tmp_path):
    (tmp_path / "work" / "tracker-one").mkdir(parents=True)
    (tmp_path / "work" / "tracker-two").mkdir()
    store.create_chat("c1", cwd=str(tmp_path))
    await page.goto("/chat#c1")
    await page.click("#cwd")
    await page.fill("#cwd-input", f"{tmp_path}/wo")
    await page.wait_for_timeout(400)
    await page.press("#cwd-input", "Tab")
    await expect(page.locator("#cwd-input")).to_have_value(f"{tmp_path}/work/")
    await page.type("#cwd-input", "t")
    await page.wait_for_timeout(400)
    await page.press("#cwd-input", "Tab")
    await expect(page.locator("#cwd-input")).to_have_value(f"{tmp_path}/work/tracker-")
    options = page.locator("#workspaces option")
    await expect(options.nth(0)).to_have_attribute("value", f"{tmp_path}/work/tracker-one/")
    await expect(options.nth(1)).to_have_attribute("value", f"{tmp_path}/work/tracker-two/")


async def test_a_chat_quiet_for_a_week_folds_into_older_and_a_message_brings_it_back(page, store):
    store.create_chat("c1", title="this week")
    store.create_chat("c2", title="last month")
    month_ago = (datetime.now(UTC) - timedelta(days=30)).isoformat(timespec="seconds")
    hour_ago = (datetime.now(UTC) - timedelta(hours=1)).isoformat(timespec="seconds")
    store._db.execute("UPDATE chats SET updated_at = ? WHERE id = 'c2'", (month_ago,))
    store._db.execute("UPDATE chats SET updated_at = ? WHERE id = 'c1'", (hour_ago,))
    await page.goto("/chat")
    await expect(page.locator("#chats > li .title")).to_have_text(["this week"])
    await expect(page.locator("#archive-here summary")).to_have_text("Archive (1)")
    await expect(page.locator("#archive-here li .title")).to_be_hidden()
    await page.click("#archive-here summary")
    await page.click("#archive-here li")
    await send(page, "hello")
    await expect(page.locator(".msg.assistant")).to_have_text("new 1: hello")
    await expect(page.locator("#chats > li .title")).to_have_text(["last month", "this week"])
    await expect(page.locator("#archive-here")).to_be_empty()


async def test_the_list_shows_ten_chats_and_any_that_needs_a_look_until_show_more(page, store):
    for n in range(14, 0, -1):
        store.create_chat(f"c{n}", title=f"chat {n}")
    store.add_chat_message("c13", "assistant", "done")
    shown = page.locator("#chats > li:visible .title")
    latest = [f"chat {n}" for n in range(1, 11)]
    await page.goto("/chat#c12")
    await expect(shown).to_have_text([*latest, "chat 12", "chat 13"])
    await page.click("text=Show 2 more")
    await expect(shown).to_have_count(14)
    await page.click("#chats li:has-text('chat 14')")
    await expect(page.locator("#chats li.on .title")).to_have_text("chat 14")
    await expect(shown).to_have_count(14)
    await page.click("text=Show less")
    await expect(shown).to_have_text([*latest, "chat 13", "chat 14"])


async def test_a_phone_shows_the_list_or_one_chat_and_nothing_wider_than_the_screen(page, store):
    store.create_chat("c1", title="first")
    store.add_chat_message("c1", "assistant", "```\n" + "x" * 300 + "\n```")
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.goto("/chat")
    await expect(page.locator("aside")).to_be_visible()
    await expect(page.locator("main")).to_be_hidden()
    await page.click("#chats li")
    await expect(page.locator(".msg.assistant")).to_be_visible()
    await expect(page.locator("aside")).to_be_hidden()
    assert await page.evaluate("document.documentElement.scrollWidth") == 390
    await page.click("#back")
    await expect(page.locator("main")).to_be_hidden()
    await page.click("#new")
    await expect(page.locator("#text")).to_be_visible()
    await expect(page.locator("aside")).to_be_hidden()


async def test_the_same_error_again_shows_once_with_a_count(page, store):
    store.create_chat("c1")
    store.add_chat_message("c1", "assistant", "No change.")
    for _ in range(2):
        store.add_chat_message("c1", "error", "API Error: no credentials")
    await page.goto("/chat#c1")
    times = page.locator(".msg.error .times")
    await expect(times).to_have_text(re.compile(r"^2 times · last \d\d:\d\d( [AP]M)?$"))
    store.add_chat_message("c1", "error", "API Error: no credentials")
    store.add_chat_message("c1", "error", "API Error: rate limit")
    await page.evaluate("refresh()")
    await expect(page.locator(".msg.error")).to_have_count(2)
    first = page.locator(".msg.error").first
    await expect(first).to_contain_text("API Error: no credentials3 times · last ")
    await expect(page.locator(".msg.error").last).to_have_text("API Error: rate limit")


async def test_a_dot_marks_an_unread_reply_or_error_until_the_chat_opens(page, store):
    store.create_chat("c1", title="replied")
    store.add_chat_message("c1", "assistant", "done")
    store.create_chat("c2", title="failed")
    store.add_chat_message("c2", "error", "Blocked: rm -rf /")
    store.create_chat("c3", title="read")
    store.mark_read("c3", store.add_chat_message("c3", "assistant", "seen"))
    await page.goto("/chat")
    dots = page.locator("#chats li .dot")
    await expect(dots).to_have_count(2)
    await expect(page.locator("#chats li", has_text="replied").locator(".dot")).to_have_class(
        "dot reply"
    )
    await expect(page.locator("#chats li", has_text="failed").locator(".dot")).to_have_class(
        "dot problem"
    )
    await page.click("#chats li >> text=failed")
    await expect(page.locator(".msg.error")).to_be_visible()
    await expect(dots).to_have_count(1)
    assert store.chat("c2")["unread"] == ""


async def test_an_archived_chat_waits_in_the_archive_until_a_message(page, store):
    store.create_chat("c1", title="short one")
    store.add_chat_message("c1", "assistant", "done")
    store.create_chat("c2", title="keep")
    await page.goto("/chat")
    await page.hover("#chats li >> text=short one")
    await page.click("#chats li:has-text('short one') .arch")
    await expect(page.locator("#chats > li .title")).to_have_text(["keep"])
    await expect(page.locator("#archive-here summary")).to_have_text("Archive (1)")
    assert store.chat("c1")["archived"] is True
    await page.click("#archive-here summary")
    await page.click("#archive-here li")
    await send(page, "one more")
    await expect(page.locator(".msg.assistant").last).to_have_text("new 1: one more")
    await expect(page.locator("#chats > li .title")).to_have_text(["short one", "keep"])
    await expect(page.locator("#archive-here")).to_be_empty()


async def test_the_archive_button_in_the_archive_takes_a_chat_out(page, store):
    store.create_chat("c1", title="old")
    store.add_chat_message("c1", "assistant", "done")
    store.archive_chat("c1", True)
    await page.goto("/chat")
    await page.click("#archive-here summary")
    await page.hover("#archive-here li")
    await page.click("#archive-here li .arch")
    await expect(page.locator("#chats > li .title")).to_have_text(["old"])
    assert store.chat("c1")["archived"] is False


async def test_the_archive_stays_closed_when_the_open_chat_goes_into_it(page, store):
    store.create_chat("c1", title="short one")
    store.add_chat_message("c1", "assistant", "done")
    await page.goto("/chat#c1")
    await page.hover("#chats li")
    await page.click("#chats li .arch")
    await expect(page.locator("#archive-here summary")).to_have_text("Archive (1)")
    await expect(page.locator("#archive-here details")).to_have_js_property("open", False)


async def test_long_words_tool_runs_and_tables_stay_inside_a_phone_screen(page, store):
    store.create_chat("c1")
    for n in range(8):
        store.add_chat_message("c1", "tool", f"mcp__server-with-a-long-name__ToolNumber{n}")
    word = "a" * 120
    table = "| " + " | ".join(f"column {n}" for n in range(12)) + " |\n" + "|---" * 12 + "|"
    store.add_chat_message("c1", "assistant", f"See `{word}` and {word}.\n\n{table}")
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.goto("/chat#c1")
    await expect(page.locator(".msg.assistant")).to_be_visible()
    widths = await page.evaluate(
        "[...document.querySelectorAll('.log')].map((l) => l.scrollWidth - l.clientWidth)"
    )
    assert widths == [0]


async def test_stop_warns_only_about_background_agents(page):
    await page.goto("/chat")
    ask = "(tasks) => stopQuestion(tasks)"
    assert await page.evaluate(ask, [{"kind": "Shell"}]) == ""
    assert await page.evaluate(ask, [{"kind": "Agent"}, {"kind": "Shell"}]) == (
        "Stop also ends the background agent of this chat. Claude Code cannot stop only this"
        " reply. Stop?"
    )
    assert "the 2 background agents" in await page.evaluate(ask, [{"kind": "Agent"}] * 2)


async def test_enter_on_a_touch_screen_adds_a_line_and_send_sends(site, store):
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        context = await browser.new_context(
            base_url=site, viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
        )
        page = await context.new_page()
        await page.goto("/chat")
        await page.click("#new")
        await page.type("#text", "one")
        await page.press("#text", "Enter")
        await page.type("#text", "two")
        await expect(page.locator("#text")).to_have_value("one\ntwo")
        assert store.chats() == []
        await page.click("#send")
        await expect(page.locator(".msg.assistant")).to_have_text("new 1: one\ntwo")
        await browser.close()


async def test_a_scheduled_prompt_shows_as_a_card_not_as_your_message(page, store):
    store.create_chat("c1")
    store.add_chat_message("c1", "user", "watch the build")
    text = '<agent-prompt source="scheduled">\nMerge watch: read the pipeline.\n</agent-prompt>'
    store.add_chat_message("c1", "user", text, asked=False)
    await page.goto("/chat#c1")
    await expect(page.locator(f"{LOG} .say")).to_have_text(["watch the build"])
    await expect(page.locator(f"{LOG} .event.peer summary")).to_have_text(
        "Scheduled Merge watch: read the pipeline."
    )
