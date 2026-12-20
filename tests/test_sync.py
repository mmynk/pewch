from support import FakeSource, review

from pewch.model import parse_task
from pewch.plugins import Plugin
from pewch.reviews import ReviewError, Reviews
from pewch.tasks.sync import Syncer


class Rows(Plugin):
    def __init__(self, rows):
        super().__init__(name="ops", label="Ops")
        self.rows = rows

    async def collect(self, ctx):
        return self.rows


def make(store, fetch, plugins=None):
    return Syncer(store, plugins or {}, Reviews([FakeSource(fetch)]), ctx=None, interval=3600)


async def test_syncs_reviews_of_open_tasks_and_unread_reviews_of_done_tasks(store):
    store.upsert_tasks(
        [
            parse_task("demo", {"id": "a", "name": "A", "reviews": ["PR-1", "PR-2"]}),
            parse_task("demo", {"id": "b", "name": "B", "reviews": ["PR-2"]}),
            parse_task(
                "demo", {"id": "c", "name": "C", "reviews": ["PR-3", "PR-4"], "status": "done"}
            ),
        ]
    )
    store.set_review_state(review("PR-3"))
    asked = []

    async def fetch(review_id):
        asked.append(review_id)
        return review(review_id)

    await make(store, fetch).run_once()
    assert sorted(asked) == ["PR-1", "PR-2", "PR-4"]
    assert sorted(store.review_states()) == ["PR-1", "PR-2", "PR-3", "PR-4"]
    assert store.get_meta("last_sync") is not None


async def test_merged_review_is_not_asked_again(store):
    store.upsert_tasks([parse_task("demo", {"id": "a", "name": "A", "reviews": ["PR-1"]})])
    store.set_review_state(review("PR-1", "merged"))
    asked = []

    async def fetch(review_id):
        asked.append(review_id)
        return review(review_id)

    await make(store, fetch).run_once()
    assert asked == []


async def test_a_state_in_another_shape_is_read_again_on_a_done_task(store):
    store.upsert_tasks(
        [parse_task("demo", {"id": "a", "name": "A", "reviews": ["PR-1"], "status": "done"})]
    )
    store.set_review_state(review("PR-1"))
    store._db.execute("UPDATE review_state SET data = ?", ('{"id": "PR-1", "label": "open"}',))
    asked = []

    async def fetch(review_id):
        asked.append(review_id)
        return review(review_id, "merged")

    await make(store, fetch).run_once()
    assert asked == ["PR-1"]
    assert store.review_states()["PR-1"].state.label == "merged"


async def test_fetch_error_is_stored_per_review(store):
    store.upsert_tasks([parse_task("demo", {"id": "a", "name": "A", "reviews": ["PR-1"]})])

    async def fetch(review_id):
        raise ReviewError("no answer in 60 s")

    await make(store, fetch).run_once()
    assert store.review_states()["PR-1"].error == "no answer in 60 s"


async def test_plugin_rows_are_validated_and_stored(store):
    async def fetch(review_id):
        return review(review_id)

    syncer = make(store, fetch, {"ops": Rows([{"id": "x", "name": "X"}])})
    await syncer.run_once()
    assert [(s.task.project, s.task.id) for s in store.tasks()] == [("ops", "x")]
    assert syncer.last_error is None


async def test_bad_plugin_row_is_reported_not_stored(store):
    async def fetch(review_id):
        return review(review_id)

    syncer = make(store, fetch, {"ops": Rows([{"id": "x"}])})
    await syncer.run_once()
    assert store.tasks() == []
    assert syncer.last_error == "ops: name: required"
