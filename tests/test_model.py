import re

import pytest

from pewch.model import InvalidTask, Task, parse_task, set_review_ids


def test_full_row_parses_to_the_expected_task(ticket_links):
    task = parse_task(
        "demo",
        {
            "id": "alpha-rename-ui",
            "name": " Alpha rename in beta UI ",
            "description": "Use alpha in every label.",
            "status": "in_review",
            "priority": "high",
            "reviews": ["PR-2", "PR-2"],
            "next_action": "Merge after rebase",
            "owner": "session demo-1",
            "decision": "",
            "blocked_by": ["PR-1"],
            "parent": "alpha-rename",
            "links": {"explainer": "explainers/alpha.html", "ticket": "T-100"},
        },
    )
    assert task == Task(
        id="alpha-rename-ui",
        project="demo",
        name="Alpha rename in beta UI",
        description="Use alpha in every label.",
        status="in_review",
        priority="high",
        reviews=("PR-2",),
        next_action="Merge after rebase",
        owner="session demo-1",
        decision="",
        blocked_by=("PR-1",),
        parent="alpha-rename",
        links={"explainer": "explainers/alpha.html", "ticket": "T-100"},
    )


def test_defaults_fill_missing_optional_fields():
    task = parse_task("demo", {"id": "a", "name": "A"})
    assert (task.status, task.priority, task.reviews, task.links) == ("todo", "normal", (), {})


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({"id": "a", "name": "A", "stauts": "done"}, "unknown field"),
        ({"name": "A"}, "id: required"),
        ({"id": "A B", "name": "A"}, "id:"),
        ({"id": "a", "name": "A", "status": "waiting"}, "status:"),
        ({"id": "a", "name": "A", "reviews": ["PR 1"]}, "reviews:"),
        ({"id": "a", "name": "A", "reviews": "PR-1"}, "reviews: must be a list"),
        ({"id": "a", "name": "A", "parent": "a"}, "own parent"),
        ({"id": "a", "name": "A", "links": {"slack": "javascript:alert(1)"}}, "links.slack"),
        ({"id": "a", "name": "A", "links": {"explainer": "../secret"}}, "links.explainer"),
        ({"id": "a", "name": "A", "links": {"explainer": "/etc/passwd"}}, "links.explainer"),
        ({"id": "a", "name": "A", "links": {"wiki": "https://w"}}, "unknown kind"),
        ({"id": "a", "name": "A", "links": {"ticket": "T-1"}}, "unknown kind"),
        ({"id": "a", "name": 5}, "name: must be a string"),
    ],
)
def test_bad_rows_name_the_field(raw, message):
    with pytest.raises(InvalidTask, match=message):
        parse_task("demo", raw)


def test_a_review_id_must_fit_a_loaded_source():
    set_review_ids([(re.compile(r"PR-\d+"), "PR-12")])
    try:
        assert parse_task("demo", {"id": "a", "name": "A", "reviews": ["PR-1"]}).reviews == (
            "PR-1",
        )
        with pytest.raises(InvalidTask, match="'12345' is not a review id like PR-12"):
            parse_task("demo", {"id": "a", "name": "A", "reviews": ["12345"]})
    finally:
        set_review_ids([])
