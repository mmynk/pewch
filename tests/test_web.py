import asyncio
import base64
import json
from pathlib import Path

import pytest
from support import make_app

from pewch.web import app as web_mod
from pewch.web.app import CHAT, HUB

ROW = {"id": "a", "name": "A", "reviews": ["PR-1"], "decision": "Ship on Friday?"}
JSON = {"Content-Type": "application/json"}


@pytest.fixture
def docs(tmp_path):
    root = tmp_path / "docs"
    (root / "explainers").mkdir(parents=True)
    (root / "explainers" / "one.html").write_text("<p>one</p>")
    (root / "notes.md").write_text("# Beta notes\n\n| a | b |\n|---|---|\n| 1 | 2 |\n")
    (root / "scratch").mkdir()
    (root / "scratch" / "private.md").write_text("# Private")
    (root / "plan.json").write_text("{}")
    (tmp_path / "secret.txt").write_text("secret")
    return root


@pytest.fixture
async def client(aiohttp_client, store, docs, tmp_path):
    app, chat = make_app(store, tmp_path, docs)
    yield await aiohttp_client(app)
    await chat.close(keep=False)


async def test_import_then_list(client):
    resp = await client.post("/api/import", json={"project": "demo", "tasks": [ROW]})
    assert (resp.status, await resp.json()) == (200, {"imported": 1, "changed": 1})
    body = await (await client.get("/api/tasks")).json()
    assert body["projects"] == [{"name": "demo", "label": "Demo"}]
    (task,) = body["tasks"]
    assert (task["key"], task["decision"], task["review_states"][0]["id"]) == (
        "demo:a",
        "Ship on Friday?",
        "PR-1",
    )


async def test_one_bad_row_rejects_the_whole_import(client):
    tasks = [ROW, {"id": "b", "name": "B", "status": "waiting"}, ROW]
    resp = await client.post("/api/import", json={"project": "demo", "tasks": tasks})
    body = await resp.json()
    assert resp.status == 400
    assert [(e["index"], e["id"]) for e in body["errors"]] == [(1, "b"), (2, "a")]
    assert (await (await client.get("/api/tasks")).json())["tasks"] == []


async def test_unknown_project_is_refused(client):
    resp = await client.post("/api/import", json={"project": "nope", "tasks": []})
    assert resp.status == 400
    assert "has no plugin" in await resp.text()


async def test_foreign_host_header_is_refused(client):
    resp = await client.get("/api/tasks", headers={"Host": "evil.example:8765"})
    assert resp.status == 403


async def test_tunnel_port_on_localhost_is_allowed(client):
    resp = await client.get("/api/tasks", headers={"Host": "localhost:9000"})
    assert resp.status == 200


async def test_write_from_another_site_is_refused(client):
    resp = await client.post(
        "/api/import",
        json={"project": "demo", "tasks": [ROW]},
        headers={"Origin": "https://evil.example"},
    )
    assert resp.status == 403


async def test_write_from_a_sandboxed_doc_is_refused(client):
    resp = await client.post("/api/refresh", data="{}", headers={**JSON, "Origin": "null"})
    assert resp.status == 403


async def test_write_from_own_page_is_allowed(client):
    resp = await client.post(
        "/api/refresh", data="{}", headers={**JSON, "Origin": "http://localhost:9000"}
    )
    assert resp.status == 202


async def test_write_from_a_named_origin_is_allowed_and_only_from_it(
    aiohttp_client, store, tmp_path
):
    app, chat = make_app(store, tmp_path, origins=["https://pewch.tail1234.ts.net"])
    client = await aiohttp_client(app)
    named = {**JSON, "Origin": "https://pewch.tail1234.ts.net"}
    other = {**JSON, "Origin": "https://evil.tail1234.ts.net"}
    assert (await client.post("/api/refresh", data="{}", headers=named)).status == 202
    assert (await client.post("/api/refresh", data="{}", headers=other)).status == 403
    form = {"Content-Type": "text/plain", "Origin": "https://pewch.tail1234.ts.net"}
    assert (await client.post("/api/refresh", data="{}", headers=form)).status == 415
    await chat.close(keep=False)


@pytest.mark.parametrize(
    "address",
    [
        {"Host": "mac.tail1234.ts.net"},
        {"Host": "localhost", "X-Forwarded-Host": "mac.tail1234.ts.net"},
        {"Host": "mac.tail1234.ts.net:8443"},
    ],
    ids=["port", "socket", "other-https-port"],
)
async def test_only_the_owner_and_named_tailscale_logins_get_in(
    aiohttp_client, store, tmp_path, address
):
    app, chat = make_app(
        store, tmp_path, owner="me@example.com", tailscale_users=["friend@example.com"]
    )
    client = await aiohttp_client(app)
    me = {**address, "Tailscale-User-Login": "Me@example.com"}
    friend = {**address, "Tailscale-User-Login": "friend@example.com"}
    other = {**address, "Tailscale-User-Login": "you@example.com"}
    assert (await client.get("/api/tasks", headers=me)).status == 200
    assert (await client.get("/api/tasks", headers=friend)).status == 200
    assert (await client.get("/api/tasks", headers=other)).status == 403
    assert (await client.get("/api/tasks", headers=address)).status == 403
    page = address.get("X-Forwarded-Host", address["Host"])
    own = {**JSON, **me, "Origin": f"https://{page}"}
    foreign = {**JSON, **me, "Origin": "https://evil.tail1234.ts.net"}
    assert (await client.post("/api/refresh", data="{}", headers=own)).status == 202
    assert (await client.post("/api/refresh", data="{}", headers=foreign)).status == 403
    await chat.close(keep=False)


@pytest.mark.parametrize(
    "passed_on",
    [
        {"X-Forwarded-For": "100.101.102.103"},
        {"X-Forwarded-For": "fd7a:115c:a1e0::1"},
        {"X-Forwarded-For": "203.0.113.7", "Tailscale-Funnel-Request": "?1"},
    ],
    ids=["ipv4", "ipv6", "funnel"],
)
async def test_a_loopback_host_from_tailscale_still_needs_a_login(
    aiohttp_client, store, tmp_path, passed_on
):
    app, chat = make_app(store, tmp_path, owner="me@example.com")
    client = await aiohttp_client(app)
    headers = {"Host": "localhost", "X-Forwarded-Host": "localhost", **passed_on}
    assert (await client.get("/api/tasks", headers=headers)).status == 403
    mine = {**headers, "Tailscale-User-Login": "me@example.com"}
    assert (await client.get("/api/tasks", headers=mine)).status == 200
    await chat.close(keep=False)


async def test_no_login_is_refused_when_the_owner_is_unknown(aiohttp_client, store, tmp_path):
    app, chat = make_app(store, tmp_path, owner="")
    client = await aiohttp_client(app)
    resp = await client.get("/api/tasks", headers={"Host": "mac.tail1234.ts.net"})
    assert resp.status == 403
    await chat.close(keep=False)


async def test_a_forged_tailnet_address_does_not_open_another_host(aiohttp_client, store, tmp_path):
    app, chat = make_app(store, tmp_path, tailscale_users=["me@example.com"])
    client = await aiohttp_client(app)
    forged = {
        "Host": "evil.example",
        "X-Forwarded-Host": "mac.tail1234.ts.net",
        "Tailscale-User-Login": "me@example.com",
    }
    assert (await client.get("/api/tasks", headers=forged)).status == 403
    look_alike = {**forged, "Host": "evil-ts.net"}
    assert (await client.get("/api/tasks", headers=look_alike)).status == 403
    await chat.close(keep=False)


async def test_form_post_is_refused(client):
    resp = await client.post(
        "/api/import", data="project=demo", headers={"Content-Type": "text/plain"}
    )
    assert resp.status == 415


async def test_explainer_is_served_sandboxed(client):
    resp = await client.get("/docs/demo/explainers/one.html")
    assert (resp.status, await resp.text()) == (200, "<p>one</p>")
    assert resp.headers["Content-Security-Policy"].startswith("sandbox")


@pytest.mark.parametrize(
    "path",
    ["/docs/demo/../secret.txt", "/docs/demo/%2e%2e/secret.txt", "/docs/demo/explainers/none"],
)
async def test_path_outside_docs_is_not_found(client, path):
    resp = await client.get(path)
    assert resp.status == 404


async def test_event_stream_sends_the_boot_id_then_the_version(client):
    resp = await client.get("/api/events")
    assert resp.headers["Content-Type"] == "text/event-stream"
    assert await resp.content.readline() == b"event: boot\n"
    assert (await resp.content.readline()).startswith(b"data: ")
    assert await resp.content.readline() == b"\n"
    assert await resp.content.readline() == b"event: version\n"
    resp.close()


async def test_index_and_static_files_are_served(client):
    assert (await client.get("/")).status == 200
    assert (await client.get("/static/app.js")).status == 200
    assert (await client.get("/api/format")).status == 200


async def test_fonts_come_from_the_home_and_other_static_files_from_the_package(client, tmp_path):
    assert (await client.get("/static/fonts/merriweather-normal.woff2")).status == 404
    (tmp_path / "fonts" / "merriweather-normal.woff2").write_bytes(b"font")
    resp = await client.get("/static/fonts/merriweather-normal.woff2")
    assert (resp.status, await resp.read()) == (200, b"font")
    assert (await client.get("/static/theme.css")).status == 200


async def test_docs_list_and_search(client):
    body = await (await client.get("/api/docs")).json()
    assert body["projects"] == {"demo": "Demo"}
    assert [(d["path"], d["url"]) for d in body["docs"]] == [
        ("explainers/one.html", "/docs/demo/explainers/one.html"),
        ("notes.md", "/docs/demo/notes.md"),
    ]
    found = await (await client.get("/api/docs/search", params={"q": "beta"})).json()
    assert [r["title"] for r in found["results"]] == ["Beta notes"]


async def test_markdown_is_rendered_sandboxed_without_scripts(client):
    resp = await client.get("/docs/demo/notes.md")
    assert resp.content_type == "text/html"
    assert resp.headers["Content-Security-Policy"] == "sandbox allow-popups"
    assert "<td>1</td>" in await resp.text()
    raw = await client.get("/docs/demo/notes.md", params={"raw": "1"})
    assert (raw.content_type, (await raw.text()).startswith("# Beta notes")) == ("text/plain", True)


@pytest.mark.parametrize("path", ["/docs/demo/scratch/private.md", "/docs/demo/plan.json"])
async def test_private_files_are_not_served(client, path):
    assert (await client.get(path)).status == 404


async def test_docs_page_and_unknown_project(client):
    assert (await client.get("/docs")).status == 200
    assert (await client.get("/docs/")).status == 200
    assert (await client.get("/api/docs", params={"project": "nope"})).status == 404


async def test_static_files_are_not_cached(client):
    resp = await client.get("/static/app.js")
    assert resp.headers["Cache-Control"] == "no-cache"


async def test_shutdown_ends_open_event_streams(client):
    resp = await client.get("/api/events")
    for _ in range(6):
        await resp.content.readline()
    client.app[HUB].close()
    assert await asyncio.wait_for(resp.content.read(), 5) == b""


async def test_chat_round_trip(client):
    resp = await client.post("/api/chats", data="{}", headers=JSON)
    chat_id = (await resp.json())["id"]
    assert resp.status == 201
    resp = await client.post(f"/api/chats/{chat_id}/messages", json={"text": "hi"})
    assert resp.status == 202
    for _ in range(100):
        body = await (await client.get(f"/api/chats/{chat_id}")).json()
        if not body["chat"]["running"]:
            break
        await asyncio.sleep(0.05)
    assert [m["role"] for m in body["messages"]] == ["user", "tool", "assistant"]
    assert body["messages"][2]["html"] == "<p>new 1: hi</p>"
    assert "html" not in body["messages"][0]
    assert body["messages"][0]["parts"] == [{"kind": "text", "text": "hi", "html": "<p>hi</p>"}]
    assert body["draft"] == ""
    for _ in range(100):
        listed = await (await client.get("/api/chats")).json()
        if listed["chats"][0]["title"] != "hi":
            break
        await asyncio.sleep(0.05)
    assert [c["title"] for c in listed["chats"]] == ["Named: hi"]


async def test_chat_message_needs_text_and_a_known_chat(client):
    resp = await client.post("/api/chats/nope/messages", json={"text": "hi"})
    assert resp.status == 404
    chat_id = (await (await client.post("/api/chats", data="{}", headers=JSON)).json())["id"]
    assert (await client.post(f"/api/chats/{chat_id}/messages", json={"x": 1})).status == 400
    assert (await client.post(f"/api/chats/{chat_id}/messages", json={"text": " "})).status == 409
    bad_id = {"text": "hi", "id": "a b"}
    assert (await client.post(f"/api/chats/{chat_id}/messages", json=bad_id)).status == 400


async def test_chat_write_from_another_site_is_refused(client):
    resp = await client.post(
        "/api/chats", data="{}", headers={**JSON, "Origin": "https://evil.example"}
    )
    assert resp.status == 403


async def test_chat_page_forbids_inline_scripts(client):
    resp = await client.get("/chat")
    csp = resp.headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "unsafe-inline" not in csp


async def test_a_quiet_event_stream_sends_ping_events(client, monkeypatch):
    monkeypatch.setattr(web_mod, "HEARTBEAT_S", 0.05)
    events = await client.get("/api/events")
    lines = [await asyncio.wait_for(events.content.readline(), 5) for _ in range(9)]
    events.close()
    assert lines[6:9] == [b"event: ping\n", b"data: 1\n", b"\n"]


async def test_event_stream_sends_the_answer_so_far(client):
    events = await client.get("/api/events")
    chat_id = (await (await client.post("/api/chats", data="{}", headers=JSON)).json())["id"]
    await client.post(f"/api/chats/{chat_id}/messages", json={"text": "SLOW"})
    for _ in range(200):
        line = await asyncio.wait_for(events.content.readline(), 5)
        if line == b"event: draft\n":
            data = json.loads((await events.content.readline()).removeprefix(b"data: "))
            break
    else:
        raise AssertionError("no draft event")
    assert data["chat"] == chat_id
    assert data["text"].startswith("tick")
    await client.post(f"/api/chats/{chat_id}/stop", json={})
    events.close()


async def test_stop_with_undo_gives_back_the_message(client):
    chat_id = (await (await client.post("/api/chats", data="{}", headers=JSON)).json())["id"]
    await client.post(f"/api/chats/{chat_id}/messages", json={"text": "HUSH hi"})
    for _ in range(200):
        body = await (await client.get(f"/api/chats/{chat_id}")).json()
        if body["messages"]:
            break
        await asyncio.sleep(0.05)
    bad = await client.post(f"/api/chats/{chat_id}/stop", json={"undo": "yes"})
    assert bad.status == 400
    resp = await client.post(f"/api/chats/{chat_id}/stop", json={"undo": True})
    assert await resp.json() == {"stopping": True, "restored": "HUSH hi"}
    body = await (await client.get(f"/api/chats/{chat_id}")).json()
    assert body["messages"] == []


SESSION = "11111111-1111-4111-8111-111111111111"


@pytest.fixture
def transcript(tmp_path):
    folder = tmp_path / "proj"
    folder.mkdir()
    path = tmp_path / "projects" / "-proj" / f"{SESSION}.jsonl"
    path.parent.mkdir(parents=True)
    lines = [
        {"type": "user", "cwd": str(folder), "message": {"content": "Plan the alpha"}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "**Done**"}]}},
        {"type": "custom-title", "customTitle": "alpha-plan"},
    ]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    return folder


async def test_sessions_are_listed(client, transcript, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_AGENTS", "[]")
    body = await (await client.get("/api/sessions")).json()
    assert body["error"] is None
    assert [(s["id"], s["title"], s["live"], s["hosted"]) for s in body["sessions"]] == [
        (SESSION, "alpha-plan", False, False)
    ]


async def test_continue_hosts_an_ended_session_with_its_history(client, transcript):
    resp = await client.post(f"/api/sessions/{SESSION}/continue", json={})
    assert (resp.status, await resp.json()) == (200, {"id": SESSION})
    resp = await client.post(f"/api/sessions/{SESSION}/continue", json={})
    body = await (await client.get(f"/api/chats/{SESSION}")).json()
    assert [(m["role"], m["text"]) for m in body["messages"]] == [
        ("user", "Plan the alpha"),
        ("assistant", "**Done**"),
    ]
    assert body["messages"][1]["html"] == "<p><strong>Done</strong></p>"
    assert (body["chat"]["title"], body["chat"]["cwd"]) == ("alpha-plan", str(transcript))
    await client.post(f"/api/chats/{SESSION}/messages", json={"text": "WHERE"})
    body = await wait_idle(client, SESSION)
    assert body["messages"][-1]["text"] == f"resume 1: {transcript}"


async def test_continue_is_refused_while_another_process_runs_the_session(
    client, transcript, monkeypatch
):
    monkeypatch.setenv("FAKE_CLAUDE_AGENTS", json.dumps([{"sessionId": SESSION}]))
    resp = await client.post(f"/api/sessions/{SESSION}/continue", json={})
    assert resp.status == 409
    assert "branch it" in await resp.text()
    body = await (await client.get("/api/sessions")).json()
    assert body["sessions"][0]["live"] is True


async def test_continue_is_refused_when_the_live_list_fails(client, transcript, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_AGENTS_EXIT", "1")
    resp = await client.post(f"/api/sessions/{SESSION}/continue", json={})
    assert resp.status == 503


async def test_a_resume_is_refused_when_the_session_opens_elsewhere_later(
    client, transcript, monkeypatch
):
    await client.post(f"/api/sessions/{SESSION}/continue", json={})
    monkeypatch.setenv("FAKE_CLAUDE_AGENTS", json.dumps([{"sessionId": SESSION}]))
    resp = await client.post(f"/api/chats/{SESSION}/messages", json={"text": "hi"})
    assert resp.status == 409


async def test_branch_forks_a_live_session_into_a_new_chat(client, transcript, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_AGENTS", json.dumps([{"sessionId": SESSION}]))
    resp = await client.post(f"/api/sessions/{SESSION}/branch", json={})
    assert resp.status == 201
    chat_id = (await resp.json())["id"]
    assert chat_id != SESSION
    body = await (await client.get(f"/api/chats/{chat_id}")).json()
    assert (body["chat"]["title"], body["chat"]["fork_from"]) == ("Branch: alpha-plan", SESSION)
    assert len(body["messages"]) == 2
    await client.post(f"/api/chats/{chat_id}/messages", json={"text": "WHERE"})
    body = await wait_idle(client, chat_id)
    assert body["messages"][-1]["text"] == f"fork 1: {transcript}"


@pytest.mark.parametrize("session", ["nope", "22222222-2222-4222-8222-222222222222"])
async def test_unknown_session_is_not_found(client, transcript, session):
    assert (await client.post(f"/api/sessions/{session}/continue", json={})).status == 404
    assert (await client.post(f"/api/sessions/{session}/branch", json={})).status == 404


async def wait_idle(client, chat_id):
    for _ in range(200):
        body = await (await client.get(f"/api/chats/{chat_id}")).json()
        if not body["chat"]["running"]:
            return body
        await asyncio.sleep(0.05)
    raise AssertionError("chat did not finish")


async def test_a_waiting_message_can_be_taken_back(client):
    chat_id = (await (await client.post("/api/chats", data="{}", headers=JSON)).json())["id"]
    await client.post(f"/api/chats/{chat_id}/messages", json={"text": "SLOW"})
    await client.post(f"/api/chats/{chat_id}/messages", json={"text": "later"})
    body = await (await client.get(f"/api/chats/{chat_id}")).json()
    assert body["chat"]["queued"] == [
        {
            "id": "q1",
            "text": "later",
            "cancellable": True,
            "parts": [{"kind": "text", "text": "later", "html": "<p>later</p>"}],
        }
    ]
    resp = await client.post(f"/api/chats/{chat_id}/queue/cancel", json={"id": "q1"})
    assert await resp.json() == {"texts": ["later"]}
    resp = await client.post(f"/api/chats/{chat_id}/queue/cancel", json={"id": "q1"})
    assert resp.status == 409
    assert (await client.post(f"/api/chats/{chat_id}/queue/cancel", json={"id": 1})).status == 400
    await client.post(f"/api/chats/{chat_id}/stop", json={})


async def test_a_chat_lists_its_background_tasks(client):
    chat_id = (await (await client.post("/api/chats", data="{}", headers=JSON)).json())["id"]
    await client.post(f"/api/chats/{chat_id}/messages", json={"text": "BGTASK"})
    body = await wait_idle(client, chat_id)
    assert body["chat"]["tasks"] == [
        {"kind": "Agent", "name": "Narrow the diff", "doing": "Running Show the diff"}
    ]
    listed = (await (await client.get("/api/chats")).json())["chats"]
    assert [c["tasks"] for c in listed if c["id"] == chat_id] == [body["chat"]["tasks"]]


async def _new_chat(client):
    return (await (await client.post("/api/chats", data="{}", headers=JSON)).json())["id"]


async def _attach(client, chat_id, name, data):
    body = {"name": name, "data": base64.b64encode(data).decode()}
    return await client.post(f"/api/chats/{chat_id}/files", json=body)


async def test_an_attached_file_is_saved_and_named_in_the_message(client, tmp_path):
    chat_id = await _new_chat(client)
    resp = await _attach(client, chat_id, "../shot 1.png", b"\x89PNG")
    assert resp.status == 201
    file = await resp.json()
    path = Path(file["path"])
    assert (file["name"], file["size"]) == ("shot_1.png", 4)
    assert path.parent.parent == tmp_path / "uploads" / chat_id
    assert path.read_bytes() == b"\x89PNG"
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert oct((tmp_path / "uploads").stat().st_mode & 0o777) == "0o700"
    body = {"text": "look ", "files": [file["path"]]}
    assert (await client.post(f"/api/chats/{chat_id}/messages", json=body)).status == 202
    for _ in range(100):
        messages = (await (await client.get(f"/api/chats/{chat_id}")).json())["messages"]
        if messages[-1]["role"] == "assistant":
            break
        await asyncio.sleep(0.05)
    assert messages[0]["text"] == f"look\n\nAttached file: {path}"


async def test_a_message_names_only_files_of_its_own_chat(client, tmp_path):
    one, two = await _new_chat(client), await _new_chat(client)
    other = (await (await _attach(client, two, "a.txt", b"a")).json())["path"]
    (tmp_path / "secret.txt").write_text("secret")
    for path in (other, str(tmp_path / "secret.txt"), f"{tmp_path}/uploads/{one}/../{two}/x"):
        body = {"text": "read it", "files": [path]}
        resp = await client.post(f"/api/chats/{one}/messages", json=body)
        assert (resp.status, await resp.text()) == (400, "a file is not attached to this chat")
    body = {"text": "x", "files": "a.txt"}
    assert (await client.post(f"/api/chats/{one}/messages", json=body)).status == 400


async def test_an_upload_needs_base64_and_a_size_limit(client, monkeypatch):
    chat_id = await _new_chat(client)
    resp = await client.post(
        f"/api/chats/{chat_id}/files", json={"name": "a", "data": "not base64!"}
    )
    assert resp.status == 400
    monkeypatch.setattr("pewch.chat.uploads.MAX_BYTES", 3)
    resp = await _attach(client, chat_id, "a", b"four")
    assert (resp.status, await resp.text()) == (400, "a file can have at most 0 MB")
    assert (await _attach(client, "nope", "a", b"a")).status == 404


async def _until_idle(client, chat_id):
    for _ in range(200):
        body = await (await client.get(f"/api/chats/{chat_id}")).json()
        if not body["chat"]["running"] and body["messages"]:
            return body
        await asyncio.sleep(0.05)
    raise AssertionError("the chat did not go idle")


async def test_the_folder_is_set_and_changed_only_before_the_session_starts(client, tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    chat_id = (await (await client.post("/api/chats", json={"cwd": str(first)})).json())["id"]
    assert (await (await client.get(f"/api/chats/{chat_id}")).json())["chat"]["cwd"] == str(first)
    resp = await client.post(f"/api/chats/{chat_id}/cwd", json={"cwd": str(second)})
    assert await resp.json() == {"cwd": str(second)}
    await client.post(f"/api/chats/{chat_id}/messages", json={"text": "WHERE"})
    body = await _until_idle(client, chat_id)
    assert body["messages"][-1]["text"] == f"new 1: {second}"
    resp = await client.post(f"/api/chats/{chat_id}/cwd", json={"cwd": str(first)})
    assert resp.status == 409
    listed = await (await client.get("/api/chats")).json()
    assert listed["workspaces"] == [str(second), str(tmp_path)]


@pytest.mark.parametrize(
    ("cwd", "error"),
    [("relative/dir", "give an absolute path"), ("/no/such/dir", "no such folder"), (7, "cwd")],
)
async def test_a_bad_folder_is_refused(client, cwd, error):
    resp = await client.post("/api/chats", json={"cwd": cwd})
    assert (resp.status, error in await resp.text()) == (400, True)


async def test_a_new_chat_runs_the_agent_that_the_page_picked(client):
    listed = await (await client.get("/api/chats")).json()
    assert listed["agents"] == [
        {"name": "claude", "label": "Claude"},
        {"name": "codex", "label": "Codex"},
    ]
    chat_id = (await (await client.post("/api/chats", json={"harness": "codex"})).json())["id"]
    await client.post(f"/api/chats/{chat_id}/messages", json={"text": "hello"})
    for _ in range(200):
        chat = (await (await client.get(f"/api/chats/{chat_id}")).json())["chat"]
        if not chat["running"] and chat["state"] == "idle":
            break
        await asyncio.sleep(0.05)
    messages = (await (await client.get(f"/api/chats/{chat_id}")).json())["messages"]
    assert (chat["agent"], [m["text"] for m in messages]) == ("Codex", ["hello", "turn 1: hello"])
    resp = await client.post("/api/chats", json={"harness": "other"})
    assert (resp.status, await resp.text()) == (400, "other: no such agent on this host")


async def test_delete_ends_claude_and_removes_the_chat_and_its_files(client, store, tmp_path):
    chat_id = (await (await client.post("/api/chats", json={})).json())["id"]
    data = base64.b64encode(b"x").decode()
    await client.post(f"/api/chats/{chat_id}/files", json={"name": "a.txt", "data": data})
    await client.post(f"/api/chats/{chat_id}/messages", json={"text": "SLOW"})
    for _ in range(200):
        if (await (await client.get(f"/api/chats/{chat_id}")).json())["chat"]["running"]:
            break
        await asyncio.sleep(0.05)
    resp = await client.post(f"/api/chats/{chat_id}/delete", json={})
    assert await resp.json() == {"deleted": chat_id}
    assert not client.app[CHAT].owns(chat_id)
    assert (await client.get(f"/api/chats/{chat_id}")).status == 404
    assert store.chat_messages(chat_id) == []
    assert not (tmp_path / "uploads" / chat_id).exists()


async def test_a_chat_loads_in_pages(client, store, monkeypatch):
    monkeypatch.setattr(web_mod, "PAGE", 2)
    store.create_chat("c1")
    ids = [store.add_chat_message("c1", "user", f"m{n}") for n in range(1, 6)]

    async def page(query=""):
        body = await (await client.get(f"/api/chats/c1{query}")).json()
        texts = [m["text"] for m in body["messages"]]
        return texts, body.get("more"), body.get("reset"), body["chat"]["revision"]

    assert await page() == (["m4", "m5"], True, None, 0)
    assert await page(f"?before={ids[3]}") == (["m2", "m3"], True, None, 0)
    assert await page(f"?before={ids[1]}") == (["m1"], False, None, 0)
    assert await page(f"?after={ids[3]}") == (["m5"], None, None, 0)
    assert await page(f"?after={ids[0]}") == (["m4", "m5"], True, True, 0)
    store.delete_chat_message("c1", ids[4])
    assert await page(f"?after={ids[3]}") == ([], None, None, 1)
    assert (await client.get("/api/chats/c1?before=x")).status == 400


async def test_the_folder_box_suggests_the_folders_that_complete_the_path(
    client, tmp_path, monkeypatch
):
    for name in ("alpha", "alps", "beta", ".hidden", ".hide2"):
        (tmp_path / "pick" / name).mkdir(parents=True)
    (tmp_path / "pick" / "almanac.txt").write_text("a file, not a folder")

    async def suggest(typed):
        resp = await client.get("/api/folders", params={"prefix": typed})
        return (await resp.json())["folders"]

    base = f"{tmp_path}/pick"
    assert await suggest(f"{base}/al") == [f"{base}/alpha/", f"{base}/alps/"]
    assert await suggest(f"{base}/") == [f"{base}/alpha/", f"{base}/alps/", f"{base}/beta/"]
    assert await suggest(f"{base}/.h") == [f"{base}/.hidden/", f"{base}/.hide2/"]
    assert await suggest(f"{base}/none/x") == []
    assert await suggest("relative/pa") == []
    monkeypatch.setenv("HOME", str(tmp_path))
    assert await suggest("~/pick/b") == ["~/pick/beta/"]


async def test_a_fault_answers_500_with_the_cause_in_one_line(aiohttp_client, store, tmp_path):
    app, chat = make_app(store, tmp_path)

    async def broken(request):
        raise AttributeError("module 'os' has no attribute 'pidfd_open'")

    app.router.add_get("/api/broken", broken)
    client = await aiohttp_client(app)
    response = await client.get("/api/broken")
    assert response.status == 500
    assert await response.text() == (
        "pewch failed: AttributeError: module 'os' has no attribute 'pidfd_open'."
        " The trace is in pewch.log."
    )
    assert (await client.get("/api/nothing-here")).status == 404
    await chat.close(keep=False)


async def test_reading_a_chat_clears_its_unread_mark(client, store):
    store.create_chat("c1")
    reply = store.add_chat_message("c1", "assistant", "hello")
    assert (await (await client.get("/api/chats")).json())["chats"][0]["unread"] == "reply"
    for bad in ["{}", '{"id": "1"}', '{"id": true}', '{"id": -1}']:
        response = await client.post("/api/chats/c1/read", data=bad, headers=JSON)
        assert response.status == 400
    response = await client.post("/api/chats/c1/read", data=f'{{"id": {reply}}}', headers=JSON)
    assert (response.status, await response.json()) == (200, {"read": reply})
    assert (await (await client.get("/api/chats")).json())["chats"][0]["unread"] == ""
    assert (await client.post("/api/chats/nope/read", data="{}", headers=JSON)).status == 404


async def test_archive_takes_only_true_or_false(client, store):
    store.create_chat("c1")
    for bad in ['{"archived": 1}', '{"archived": "yes"}']:
        response = await client.post("/api/chats/c1/archive", data=bad, headers=JSON)
        assert response.status == 400
    response = await client.post("/api/chats/c1/archive", data="{}", headers=JSON)
    assert (response.status, await response.json()) == (200, {"archived": True})
    assert store.chat("c1")["archived"] is True
    body = '{"archived": false}'
    assert (await client.post("/api/chats/c1/archive", data=body, headers=JSON)).status == 200
    assert store.chat("c1")["archived"] is False
    assert (await client.post("/api/chats/no/archive", data="{}", headers=JSON)).status == 404
