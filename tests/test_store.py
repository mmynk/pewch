import sqlite3

from support import review

from pewch.model import parse_task
from pewch.store import Store


def test_upsert_stores_a_row_and_bumps_the_version(store):
    heard = []
    store.on_change(heard.append)
    task = parse_task("demo", {"id": "a", "name": "A"})
    assert store.upsert_tasks([task]) == 1
    assert [s.task for s in store.tasks()] == [task]
    assert (store.version, heard) == (1, [1])


def test_same_row_again_changes_nothing(store):
    task = parse_task("demo", {"id": "a", "name": "A"})
    store.upsert_tasks([task])
    assert store.upsert_tasks([task]) == 0
    assert store.version == 1
    assert len(store.history("demo", "a")) == 1


def test_changed_row_adds_history(store):
    store.upsert_tasks([parse_task("demo", {"id": "a", "name": "A"})])
    store.upsert_tasks([parse_task("demo", {"id": "a", "name": "A", "status": "done"})])
    statuses = [data["status"] for _, data in store.history("demo", "a")]
    assert statuses == ["todo", "done"]
    assert store.version == 2


def test_same_id_in_two_projects_is_two_rows(store):
    store.upsert_tasks(
        [parse_task("demo", {"id": "a", "name": "A"}), parse_task("ops", {"id": "a", "name": "B"})]
    )
    assert [(s.task.project, s.task.name) for s in store.tasks()] == [("demo", "A"), ("ops", "B")]


def test_review_error_keeps_the_last_good_state(store):
    store.set_review_state(review("PR-1", "approved"))
    store.set_review_error("PR-1", "no answer in 60 s")
    stored = store.review_states()["PR-1"]
    assert (stored.state.label, stored.error) == ("approved", "no answer in 60 s")


def test_good_state_clears_the_error(store):
    store.set_review_error("PR-1", "boom")
    store.set_review_state(review("PR-1"))
    stored = store.review_states()["PR-1"]
    assert (stored.state.label, stored.error) == ("open", None)


def test_unchanged_review_state_does_not_bump(store):
    store.set_review_state(review("PR-1"))
    assert store.set_review_state(review("PR-1")) is False
    assert store.version == 1


def test_an_older_database_gains_the_chat_columns(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE chats (id TEXT PRIMARY KEY, title TEXT NOT NULL, session_started INTEGER"
        " NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'idle', created_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL)"
    )
    db.execute("INSERT INTO chats VALUES ('c1', 'old', 1, 'idle', 'a', 'b')")
    db.commit()
    db.close()
    s = Store(path)
    old = s.chat("c1")
    assert (old["cwd"], old["fork_from"], old["harness"], old["session_id"]) == (
        None,
        None,
        "claude",
        "c1",
    )
    s.create_chat("c2", cwd="/w", fork_from="c1")
    assert (s.chat("c2")["cwd"], s.chat("c2")["fork_from"]) == ("/w", "c1")
    s.close()


def test_replace_chat_messages_swaps_the_history(store):
    store.create_chat("c1")
    store.add_chat_message("c1", "user", "first")
    store.replace_chat_messages("c1", [("user", "a"), ("assistant", "b")])
    assert [(m["role"], m["text"]) for m in store.chat_messages("c1")] == [
        ("user", "a"),
        ("assistant", "b"),
    ]


def test_a_reply_or_an_error_after_the_read_mark_is_unread(store):
    store.create_chat("c1")
    assert store.chat("c1")["unread"] == ""
    store.add_chat_message("c1", "user", "hi")
    assert store.chat("c1")["unread"] == ""
    reply = store.add_chat_message("c1", "assistant", "hello")
    assert store.chat("c1")["unread"] == "reply"
    store.add_chat_message("c1", "error", "Blocked: rm -rf")
    assert [c["unread"] for c in store.chats()] == ["problem"]
    heard = []
    store.on_change(heard.append)
    store.mark_read("c1", reply)
    assert store.chat("c1")["unread"] == "problem"
    store.mark_read("c1", reply + 1)
    assert store.chat("c1")["unread"] == ""
    store.mark_read("c1", reply)
    assert store.chat("c1")["unread"] == ""
    assert len(heard) == 2


def test_an_older_database_starts_with_every_chat_read(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE chats (id TEXT PRIMARY KEY, title TEXT NOT NULL, session_started INTEGER"
        " NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'idle', created_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL)"
    )
    db.execute(
        "CREATE TABLE chat_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL,"
        " at TEXT NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL)"
    )
    db.execute("INSERT INTO chats VALUES ('c1', 'old', 1, 'idle', 'a', 'b')")
    db.execute(
        "INSERT INTO chat_messages (chat_id, at, role, text) VALUES ('c1', 'a', 'error', 'x')"
    )
    db.commit()
    db.close()
    s = Store(path)
    assert s.chat("c1")["unread"] == ""
    s.add_chat_message("c1", "assistant", "new")
    assert s.chat("c1")["unread"] == "reply"
    s.close()


def test_a_message_after_the_archive_ends_it(store):
    store.create_chat("c1")
    store.archive_chat("c1", True)
    assert store.chat("c1")["archived"] is True
    store.add_chat_message("c1", "assistant", "a reply from a loop")
    assert store.chat("c1")["archived"] is False
    store.archive_chat("c1", True)
    assert [c["archived"] for c in store.chats()] == [True]
    store.archive_chat("c1", False)
    assert store.chat("c1")["archived"] is False


def test_chats_sort_by_the_last_message_from_the_person(store):
    store.create_chat("c1")
    store.create_chat("c2")
    store._db.execute("UPDATE chats SET asked_at = '2026-01-01T00:00:00+00:00' WHERE id = 'c1'")
    assert [c["id"] for c in store.chats()] == ["c2", "c1"]
    store.add_chat_message("c1", "assistant", "working on it")
    store.add_chat_message("c1", "tool", "Bash ls")
    store.add_chat_message("c1", "user", "<task-notification>done</task-notification>", asked=False)
    assert [c["id"] for c in store.chats()] == ["c2", "c1"]
    store.add_chat_message("c1", "user", "and one more thing")
    assert [c["id"] for c in store.chats()] == ["c1", "c2"]


def test_an_older_database_sorts_by_its_last_person_message(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE chats (id TEXT PRIMARY KEY, title TEXT NOT NULL, session_started INTEGER"
        " NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'idle', created_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL)"
    )
    db.execute(
        "CREATE TABLE chat_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL,"
        " at TEXT NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL)"
    )
    db.execute("INSERT INTO chats VALUES ('asked', 't', 1, 'idle', '2026-01-01', '2026-01-02')")
    db.execute("INSERT INTO chats VALUES ('busy', 't', 1, 'idle', '2026-01-01', '2026-01-09')")
    db.execute("INSERT INTO chats VALUES ('new', 't', 0, 'idle', '2026-01-03', '2026-01-03')")
    rows = [
        ("asked", "2026-01-05", "user", "hi"),
        ("busy", "2026-01-02", "user", "start"),
        ("busy", "2026-01-09", "user", "<task-notification>x</task-notification>"),
        ("busy", "2026-01-09", "assistant", "done"),
    ]
    db.executemany("INSERT INTO chat_messages (chat_id, at, role, text) VALUES (?, ?, ?, ?)", rows)
    db.commit()
    db.close()
    s = Store(path)
    assert [c["id"] for c in s.chats()] == ["asked", "new", "busy"]
    s.close()
