import re

import pytest

from pewch.model import IdLink, set_id_links
from pewch.store import Store


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


TICKET = IdLink("ticket", re.compile(r"T-\d+"), "https://tickets.example.dev/{id}", "T-12")


@pytest.fixture
def ticket_links():
    set_id_links([TICKET])
    yield
    set_id_links([])
