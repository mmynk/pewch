import pytest
from conftest import review_state

from tracker.plugins import Plugin
from tracker.sync import Syncer
from tracker.web import create_app

ROW = {"id": "a", "name": "A", "reviews": ["PR-1"], "decision": "Ship on Friday?"}
JSON = {"Content-Type": "application/json"}


@pytest.fixture
def docs(tmp_path):
    root = tmp_path / "docs"
    (root / "explainers").mkdir(parents=True)
    (root / "explainers" / "one.html").write_text("<p>one</p>")
    (tmp_path / "secret.txt").write_text("secret")
    return root


@pytest.fixture
async def client(aiohttp_client, store, docs):
    async def fetch(review_id):
        return review_state(review_id)

    plugins = {"demo": Plugin(name="demo", label="Demo", docs_root=docs)}
    syncer = Syncer(store, plugins, fetch, ctx=None, interval=3600)
    return await aiohttp_client(create_app(store, plugins, syncer))


async def test_import_then_list(client):
    resp = await client.post("/api/import", json={"project": "demo", "tasks": [ROW]})
    assert (resp.status, await resp.json()) == (200, {"imported": 1, "changed": 1})
    body = await (await client.get("/api/tasks")).json()
    assert body["projects"] == [{"name": "demo", "label": "Demo"}]
    (task,) = body["tasks"]
    assert (task["key"], task["decision"], task["review_states"][0]["review_id"]) == (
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


async def test_event_stream_sends_the_version_first(client):
    resp = await client.get("/api/events")
    assert resp.headers["Content-Type"] == "text/event-stream"
    line = await resp.content.readline()
    assert line == b"event: version\n"
    resp.close()


async def test_index_and_static_files_are_served(client):
    assert (await client.get("/")).status == 200
    assert (await client.get("/static/app.js")).status == 200
    assert (await client.get("/api/format")).status == 200
