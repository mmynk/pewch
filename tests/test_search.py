import sqlite3
import time

import pytest

from pewch.store import Store


def found(store, query):
    return [
        (chat["id"], [hit["parts"] for hit in chat["hits"]]) for chat in store.search_chats(query)
    ]


def check_index(store):
    """Raises when the index and the messages differ."""
    store._db.execute("INSERT INTO chat_search (chat_search, rank) VALUES ('integrity-check', 1)")


def test_search_needs_every_word_and_takes_a_word_start(store):
    store.create_chat("c1", title="t")
    store.add_chat_message("c1", "user", "plan the Holiday forecast")
    store.add_chat_message("c1", "assistant", "the forecast is ready")
    assert found(store, "holi fore") == [("c1", [["plan the ", "Holiday", " ", "forecast", ""]])]
    assert found(store, "holiday ready") == []
    assert found(store, "oliday") == []


def test_the_newest_match_comes_first_and_a_title_match_before_it(store):
    for chat_id, title in (("old", "t"), ("new", "t"), ("named", "Tunnel setup")):
        store.create_chat(chat_id, title=title)
    store.add_chat_message("old", "user", "tunnel 0")
    for n in range(1, 5):
        store.add_chat_message("new", "assistant", f"tunnel {n}")
    assert found(store, "tunnel") == [
        ("named", []),
        ("new", [["", "tunnel", " 4"], ["", "tunnel", " 3"], ["", "tunnel", " 2"]]),
        ("old", [["", "tunnel", " 0"]]),
    ]


def test_search_covers_only_what_the_person_and_the_agent_wrote(store):
    store.create_chat("c1", title="t")
    store.add_chat_message("c1", "tool", "Read needle.txt")
    store.add_chat_message("c1", "error", "needle failed")
    store.add_chat_message("c1", "user", "<task-notification>needle</task-notification>")
    assert found(store, "needle") == []
    store.add_chat_message("c1", "user", "<pasted_content>needle</pasted_content>")
    assert len(found(store, "needle")) == 1
    check_index(store)


def test_a_snippet_drops_markdown_marks_and_line_breaks(store):
    store.create_chat("c1", title="t")
    store.add_chat_message("c1", "assistant", "| **Holiday** | `run_all` |\n\nis next")
    assert found(store, "holiday") == [("c1", [[" ", "Holiday", " run_all is next"]])]


@pytest.mark.parametrize("query", ["", "  ", "--", '"', "*", "\0"])
def test_a_query_without_a_word_finds_nothing(store, query):
    store.create_chat("c1", title='a -- "b" *')
    store.add_chat_message("c1", "user", 'a -- "b" *')
    assert found(store, query) == []


@pytest.mark.parametrize("query", ['say "hi', "auto-post", "NOT x", "text:x", "x AND", "(x", "x\0"])
def test_query_syntax_is_plain_text(store, query):
    store.create_chat("c1", title="t")
    store.add_chat_message("c1", "user", 'say "hi" auto-post NOT text:x AND (x')
    assert len(found(store, query)) == 1


def test_a_removed_message_leaves_the_index(store):
    store.create_chat("c1", title="t")
    store.create_chat("c2", title="t")
    gone = store.add_chat_message("c1", "user", "alpha")
    store.add_chat_message("c1", "tool", "Read x")
    store.add_chat_message("c2", "user", "beta")
    store.delete_chat_message("c1", gone)
    assert found(store, "alpha") == []
    store.replace_chat_messages("c1", [("user", "gamma")])
    store.delete_chat("c2")
    assert (found(store, "beta"), len(found(store, "gamma"))) == ([], 1)
    check_index(store)


def test_an_older_database_gains_the_index_once(tmp_path):
    path = tmp_path / "old.db"
    s = Store(path)
    s.create_chat("c1", title="t")
    s.add_chat_message("c1", "user", "alpha")
    s.close()
    db = sqlite3.connect(path)
    db.executescript(
        "DROP TRIGGER chat_search_add; DROP TRIGGER chat_search_remove;"
        " DROP TABLE chat_search; DROP VIEW chat_searchable;"
    )
    db.close()
    for _ in range(2):
        s = Store(path)
        assert len(found(s, "alpha")) == 1
        check_index(s)
        s.close()


@pytest.fixture(scope="module")
def large():
    """50,000 messages in 20 chats, with 20,000 different words that start with a "w"."""
    store = Store(":memory:")
    text = "the plan for this change is ready and the tests pass " * 10
    for n in range(20):
        store.create_chat(f"c{n}", title="t")
    store._db.execute("BEGIN")
    store._db.executemany(
        "INSERT INTO chat_messages (chat_id, at, role, text) VALUES (?, '', 'user', ?)",
        ((f"c{n % 20}", f"{text} w{n * 7919 % 20000}") for n in range(50_000)),
    )
    store._db.execute("COMMIT")
    yield store
    store.close()


@pytest.mark.parametrize("query", ["the", "w"])
def test_a_search_of_a_large_history_takes_under_10_ms(large, query):
    """The best of five runs, so that a busy machine does not fail the test."""
    times = []
    for _ in range(5):
        start = time.perf_counter()
        assert len(large.search_chats(query)) == 20
        times.append(time.perf_counter() - start)
    assert min(times) < 0.01
