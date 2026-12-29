"""HTTP access that follows each site's rules instead of testing them."""

import asyncio
import time

import httpx
from protego import Protego

USER_AGENT = "tour-parser/0.2 (+https://github.com/ka1nyy/tour-parser)"
REQUEST_INTERVAL = 2.0
REQUEST_TIMEOUT = 60.0
MAX_BYTES = 16_000_000


class SourceError(Exception):
    """The operator could not be read this time."""


class Blocked(SourceError):
    """The operator does not want to be read. Nothing is retried."""


def new_http() -> httpx.AsyncClient:
    # Redirects are not followed: a search page that redirects is a login or a moved site.
    return httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT}, timeout=httpx.Timeout(30.0, connect=10.0)
    )


class PoliteClient:
    """Reads one site: robots.txt first, then one request at a time with a pause between."""

    def __init__(self, http: httpx.AsyncClient, interval: float = REQUEST_INTERVAL) -> None:
        self._http = http
        self._interval = interval
        self._next_request_at = 0.0
        self._robots: Protego | None = None

    async def get(self, url: str, params: dict[str, str] | None = None) -> str:
        target = httpx.URL(url, params=params) if params else httpx.URL(url)
        if self._robots is None:
            self._robots = await self._read_robots(target)
            self._interval = max(self._interval, self._robots.crawl_delay(USER_AGENT) or 0.0)
        if not self._robots.can_fetch(str(target), USER_AGENT):
            raise Blocked(f"robots.txt запрещает {target.path}")
        status, body = await self._request(target)
        if status != 200:
            raise SourceError(f"HTTP {status}")
        return body

    async def _read_robots(self, target: httpx.URL) -> Protego:
        status, body = await self._request(target.copy_with(raw_path=b"/robots.txt"))
        if status == 200:
            return Protego.parse(body)
        if 400 <= status < 500:
            return Protego.parse("")
        raise SourceError(f"robots.txt отвечает HTTP {status}")

    async def _request(self, target: httpx.URL) -> tuple[int, str]:
        try:
            status, body = await self._send(target)
            if status < 500:
                return status, body
        except httpx.RequestError:
            pass  # Tried once more below, where a second failure is reported.
        try:
            return await self._send(target)
        except httpx.RequestError as error:
            raise SourceError("сайт не отвечает") from error

    async def _send(self, target: httpx.URL) -> tuple[int, str]:
        await asyncio.sleep(self._next_request_at - time.monotonic())
        try:
            async with (
                asyncio.timeout(REQUEST_TIMEOUT),
                self._http.stream("GET", target) as response,
            ):
                if response.status_code in (401, 403, 429):
                    raise Blocked(f"HTTP {response.status_code}")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise SourceError(f"страница больше {MAX_BYTES // 1_000_000} МБ")
                return response.status_code, body.decode("utf-8", errors="replace")
        except TimeoutError as error:
            raise SourceError(f"нет полного ответа за {REQUEST_TIMEOUT:.0f} с") from error
        finally:
            self._next_request_at = time.monotonic() + self._interval
