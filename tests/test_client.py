import asyncio
import time
from collections.abc import Callable

import httpx
import pytest

from tour_parser import client
from tour_parser.client import Blocked, PoliteClient, SourceError, new_http

URL = "https://tours.example/search?page=1"


def get(
    answer: Callable[[httpx.Request], httpx.Response], *urls: str, interval: float = 0
) -> list[str]:
    async def run() -> list[str]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
            polite = PoliteClient(http, interval)
            return [await polite.get(url) for url in urls or [URL]]

    return asyncio.run(run())


class Server:
    def __init__(self, robots: httpx.Response, *pages: httpx.Response) -> None:
        self.robots = robots
        self.pages = list(pages)
        self.times: list[float] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.times.append(time.monotonic())
        return self.robots if request.url.path == "/robots.txt" else self.pages.pop(0)


OPEN = httpx.Response(404)
OK = httpx.Response(200, text="page")


def test_robots_txt_is_obeyed_including_wildcards() -> None:
    robots = httpx.Response(200, text="User-agent: *\nDisallow: /*?page=")
    server = Server(robots, OK)
    with pytest.raises(Blocked, match=r"robots\.txt"):
        get(server)
    assert server.pages == [OK]


def test_a_missing_robots_txt_allows_and_a_broken_one_does_not() -> None:
    assert get(Server(OPEN, OK)) == ["page"]
    with pytest.raises(SourceError):
        get(Server(httpx.Response(503), OK))


def test_requests_are_spaced_by_the_longer_of_our_pause_and_crawl_delay() -> None:
    server = Server(httpx.Response(200, text="User-agent: *\nCrawl-delay: 0.05"), OK, OK)
    get(server, URL, URL)
    assert server.times[2] - server.times[1] >= 0.05
    server = Server(OPEN, OK)
    get(server, interval=0.05)
    assert server.times[1] - server.times[0] >= 0.05


@pytest.mark.parametrize("status", [401, 403, 429])
def test_a_refusal_is_final(status: int) -> None:
    server = Server(OPEN, httpx.Response(status), OK)
    with pytest.raises(Blocked):
        get(server)
    assert server.pages == [OK]


def test_a_server_error_is_tried_once_more() -> None:
    assert get(Server(OPEN, httpx.Response(502), OK)) == ["page"]
    with pytest.raises(SourceError, match="502"):
        get(Server(OPEN, httpx.Response(502), httpx.Response(502), OK))


def test_a_redirect_is_not_followed() -> None:
    login = httpx.Response(302, headers={"Location": "/login"})
    with pytest.raises(SourceError, match="302"):
        get(Server(OPEN, login, OK))


def test_no_network_is_reported_with_the_host() -> None:
    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    with pytest.raises(SourceError, match="сайт не отвечает"):
        get(offline)


def test_an_oversized_page_is_abandoned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client, "MAX_BYTES", 3)
    with pytest.raises(SourceError, match="больше"):
        get(Server(OPEN, OK))


def test_the_program_says_who_it_is() -> None:
    assert new_http().headers["User-Agent"].startswith("tour-parser/")
