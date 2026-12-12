from playwright.async_api import expect

LOG = "#log"


async def send(page, text):
    await page.fill("#text", text)
    await page.press("#text", "Enter")


async def test_an_answer_shows_live_and_the_working_line_clears(page):
    await page.goto("/chat")
    await send(page, "hello")
    await expect(page.locator(".msg.assistant")).to_have_text("new 1: hello")
    await expect(page.locator("#working")).to_have_count(0)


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


async def test_the_copy_button_copies_the_markdown(page, store):
    store.create_chat("c1")
    store.add_chat_message("c1", "assistant", "**Done**, see `a.py`")
    await page.goto("/chat#c1")
    await page.hover(".msg.assistant")
    await page.click(".msg-actions .copy")
    await expect(page.locator(".msg-actions .copy")).to_have_class("copy done")
    assert await page.evaluate("navigator.clipboard.readText()") == "**Done**, see `a.py`"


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
