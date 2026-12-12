"""The chat page in headless Chromium, against the real server with the fake Claude.

Set TRACKER_SHOTS to a folder to save a screenshot of each test's last state, and
TRACKER_SCHEME=dark to see the dark theme. Without the browser, these tests skip; install it
once with `uv run playwright install chromium-headless-shell`.
"""

import os
from pathlib import Path

import pytest
from aiohttp.test_utils import TestServer
from support import make_app

async_api = pytest.importorskip("playwright.async_api")


@pytest.fixture
async def site(store, tmp_path):
    app, chat = make_app(store, tmp_path)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    yield f"http://127.0.0.1:{server.port}"
    await chat.close(keep=False)
    await server.close()


@pytest.fixture
async def page(site, request):
    """A page on the site. A script error in the page fails the test."""
    async with async_api.async_playwright() as p:
        try:
            browser = await p.chromium.launch()
        except async_api.Error as err:
            pytest.skip(f"no headless Chromium: {err.message.splitlines()[0]}")
        context = await browser.new_context(
            base_url=site,
            viewport={"width": 1300, "height": 900},
            color_scheme=os.environ.get("TRACKER_SCHEME", "light"),
        )
        await context.grant_permissions(["clipboard-read", "clipboard-write"], origin=site)
        page = await context.new_page()
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        yield page
        if shots := os.environ.get("TRACKER_SHOTS"):
            Path(shots).mkdir(parents=True, exist_ok=True)
            await page.screenshot(path=Path(shots) / f"{request.node.name}.png")
        await browser.close()
    assert errors == []
