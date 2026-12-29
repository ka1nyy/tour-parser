from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from samo_site import Site

from tour_parser.models import OPERATORS
from tour_parser.store import Store


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    opened = Store(tmp_path / "tours.db")
    yield opened
    opened.close()


@pytest.fixture
def sites() -> dict[str, Site]:
    return {operator.slug: Site() for operator in OPERATORS}


@pytest.fixture
def connect(sites: dict[str, Site]) -> Callable[[], httpx.AsyncClient]:
    by_host = {httpx.URL(op.search_url).host: sites[op.slug] for op in OPERATORS}
    return lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: by_host[request.url.host].answer(request))
    )


@pytest.fixture
def http(connect: Callable[[], httpx.AsyncClient]) -> httpx.AsyncClient:
    return connect()
