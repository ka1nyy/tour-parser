import asyncio
import logging
import socket
import webbrowser
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route
from starlette.templating import Jinja2Templates

from tour_parser import telegram
from tour_parser.client import new_http
from tour_parser.compare import (
    cheapest_per_day,
    cheapest_per_hotel,
    compare,
    other_names,
    programmes,
    sellers,
)
from tour_parser.market import Market
from tour_parser.models import (
    FARTHEST_DEPARTURE,
    MAX_DAYS,
    MAX_NIGHTS,
    MEAL_NAMES,
    MEALS,
    OPERATORS,
    Trip,
)
from tour_parser.party import COUPLE, MAX_ADULTS, Party, read_ages
from tour_parser.places import CITIES, COUNTRIES
from tour_parser.reader import Reader
from tour_parser.store import Filters, News, Offer, PricePoint, Store, Watch
from tour_parser.sync import REREAD_AFTER, RUNNING
from tour_parser.watch import EVERY, Schedule, cheapest, is_over, start, trip_to_read
from tour_parser.wording import (
    conditions,
    flight,
    flight_beside,
    local_time,
    long_day,
    money,
    news_hotel,
    news_rest,
    nights,
    nights_between,
    promise,
    room_beside,
    short_day,
    surcharge,
    thousands,
    watch_title,
    watch_wishes,
    weekday,
)

log = logging.getLogger(__name__)

ROWS_SHOWN = 100
NEWS_SHOWN = 10
# How often the page looks whether a watched search is due.
TICK = 60
CHART_WIDTH, CHART_HEIGHT = 160, 32
OWN_HOSTS = ["127.0.0.1", "localhost"]
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}

_templates = Jinja2Templates(Path(__file__).parent / "templates")
_templates.env.filters.update(
    flight=flight,
    local=local_time,
    money=money,
    nights=nights,
    search_link=lambda trip: f"/?{urlencode(_form(trip))}",
    short_day=short_day,
    surcharge=surcharge,
    thousands=thousands,
    weekday=weekday,
    long_day=long_day,
    news_hotel=news_hotel,
    news_rest=news_rest,
    nights_between=nights_between,
    watch_title=watch_title,
    watch_wishes=watch_wishes,
)
_templates.env.globals.update(
    meals=MEALS,
    meal_names=MEAL_NAMES,
    cities=CITIES,
    countries=COUNTRIES,
    operators=OPERATORS,
    operator_names={operator.slug: operator.name for operator in OPERATORS},
    max_adults=MAX_ADULTS,
    conditions=conditions,
    flight_beside=flight_beside,
    room_beside=room_beside,
    other_names=other_names,
    promise=promise,
    every=EVERY,
    every_hours=int(EVERY.total_seconds() // 3600),
)


@dataclass(frozen=True, slots=True)
class _Watching:
    """A watch as its page shows it."""

    watch: Watch
    link: str
    cheapest: Offer | None
    news: list[News]
    read: datetime | None
    over: bool


def create_app(
    database: Path,
    reader: Reader | None = None,
    http: Callable[[], httpx.AsyncClient] = new_http,
) -> Starlette:
    reading = reader or Reader(database, http)

    def store() -> closing[Store]:
        return closing(Store(database))

    def index(request: Request) -> Response:
        now = datetime.now(UTC)
        if not request.query_params:
            with store() as index:
                return _page(
                    request,
                    "start.html",
                    form=_defaults(),
                    searches=index.searches(now),
                    watches=len(index.watches()),
                    news=index.news_since(now - timedelta(days=1)),
                )
        query = dict(request.query_params)
        filters = _filters(query)
        trip = _trip(filters)
        with store() as index:
            offers = index.offers(filters, now)
            market = Market(index.offers(filters.route, now), index.cuts(filters, now))
            finished = index.searches(now).get(trip)
            watched = index.watching(_watch(filters, trip, None, None))
        shared_only, same_flight = "shared" in query, "same_flight" in query
        stays = compare(
            offers, shared_only=shared_only, same_flight=same_flight, max_price=filters.max_price
        )
        prices = cheapest_per_day(stays)
        day = _day(query, "day")
        if day:
            stays = [stay for stay in stays if stay.best.check_in == day]
        rows = cheapest_per_hotel(stays)
        return _page(
            request,
            "index.html",
            form=filters,
            shared_only=shared_only,
            same_flight=same_flight,
            query=urlencode(query),
            whole_query=urlencode({name: query[name] for name in query if name != "day"}),
            day=day,
            days=[trip.first_day + timedelta(days=offset) for offset in range(trip.days)],
            prices=prices,
            market=market,
            surcharges=market.surcharges([day] if day else prices),
            rows=rows[:ROWS_SHOWN],
            any_saving=any(market.saving(row.best) for row in rows[:ROWS_SHOWN]),
            sellers=sellers(rows[:ROWS_SHOWN]),
            hotels=len(rows),
            offers=len(stays),
            finished=finished,
            reading=reading.is_reading(trip),
            answers=reading.answers(trip),
            watched=watched,
            may_watch=trip.last_day >= date.today(),
            fields=query,
        )

    async def search(request: Request) -> Response:
        """Reads the prices that were not read a moment ago, and shows the results page."""
        form = await _posted(request)
        filters = _filters(form)
        trip = _trip(filters)
        if trip.first_day < date.today():
            raise HTTPException(400, "Дата вылета уже прошла.")

        def last_read() -> datetime | None:
            with store() as index:
                return index.searches(datetime.now(UTC)).get(trip)

        finished = await run_in_threadpool(last_read)
        fresh = finished is not None and datetime.now(UTC) - finished <= REREAD_AFTER
        reading.start(trip, only_missing=fresh)
        return RedirectResponse(f"/?{urlencode(form)}", status_code=303)

    def hotel(request: Request) -> Response:
        filters = _filters(request.query_params)
        with store() as index:
            now = datetime.now(UTC)
            key = index.current_key(filters.country, request.path_params["key"])
            offers = index.offers(filters, now, key)
            market = Market(index.offers(filters.route, now), index.cuts(filters, now))
            histories = {offer.id: index.history(offer.id) for offer in offers}
            trip = _trip(filters)
            watched = index.watching(_watch(filters, trip, key, None))
        rows = sorted(
            compare(offers, max_price=filters.max_price),
            key=lambda row: (row.best.check_in, row.best.price),
        )
        if not rows:
            raise HTTPException(404, "На этот отель сейчас нет предложений.")
        return _page(
            request,
            "hotel.html",
            watched=watched,
            may_watch=trip.last_day >= date.today(),
            reading=reading.is_reading(trip),
            fields={**request.query_params, "hotel": key},
            form=filters,
            query=request.url.query,
            rows=rows,
            sellers=sellers(rows),
            hotel=rows[0].best,
            market=market,
            programmes=programmes(offers),
            offers=offers,
            histories=histories,
            charts={key: _chart(points) for key, points in histories.items() if len(points) > 1},
        )

    async def add_watch(request: Request) -> Response:
        form = await _posted(request)
        filters = _filters(form)
        trip = _trip(filters)
        if trip.last_day < date.today():
            raise HTTPException(400, "Эти дни уже прошли.")

        def keep() -> None:
            now = datetime.now(UTC)
            with store() as index:
                key = name = None
                if form.get("hotel"):
                    key = index.current_key(filters.country, form["hotel"])
                    offers = index.offers(filters.route, now, key)
                    if not offers:
                        raise HTTPException(404, "На этот отель сейчас нет предложений.")
                    name = offers[0].hotel
                start(index, _watch(filters, trip, key, name, now), now)

        await run_in_threadpool(keep)
        return RedirectResponse("/watches", status_code=303)

    def watches(request: Request) -> Response:
        return watches_page(request)

    def watches_page(request: Request, status: int = 200, problem: str = "") -> Response:
        now = datetime.now(UTC)
        with store() as index:
            read = index.searches(now)
            watching = [
                _Watching(
                    watch,
                    _watch_link(watch),
                    None if is_over(watch, now) else cheapest(index, watch, now),
                    index.news(watch.id, NEWS_SHOWN),
                    read.get(trip_to_read(watch, now)),
                    is_over(watch, now),
                )
                for watch in reversed(index.watches())
            ]
            chat = telegram.stored(index)
            sending = index.setting(telegram.PROBLEM)
        return _page(
            request,
            "watches.html",
            status=status,
            watching=watching,
            chat=chat,
            sending=sending,
            problem=problem,
        )

    async def remove_watch(request: Request) -> Response:
        await _posted(request)
        with store() as index:
            index.remove_watch(request.path_params["id"])
        return RedirectResponse("/watches", status_code=303)

    async def connect_telegram(request: Request) -> Response:
        form = await _posted(request)
        try:
            with store() as index:
                async with http() as client:
                    await telegram.connect(
                        index, client, form.get("token", ""), form.get("chat", "")
                    )
        except telegram.Failed as error:
            return watches_page(request, 400, str(error))
        return RedirectResponse("/watches#telegram", status_code=303)

    async def disconnect_telegram(request: Request) -> Response:
        await _posted(request)
        with store() as index:
            telegram.disconnect(index)
        return RedirectResponse("/watches#telegram", status_code=303)

    async def read_watches() -> None:
        schedule = Schedule()
        while True:
            try:
                await run_in_threadpool(reading.read_watched, schedule)
            except Exception:
                # A database locked for a moment must not end the watching until the next start.
                log.exception("watched searches could not be started")
            await asyncio.sleep(TICK)

    def problem(request: Request, error: Exception) -> Response:
        assert isinstance(error, HTTPException)
        message = "Такой страницы нет." if error.detail == "Not Found" else error.detail
        return _page(request, "problem.html", status=error.status_code, message=message)

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        watching = asyncio.create_task(read_watches())
        yield
        watching.cancel()
        reading.stop()

    return Starlette(
        routes=[
            Route("/", index),
            Route("/search", search, methods=["POST"]),
            Route("/hotel/{key}", hotel),
            Route("/watches", watches),
            Route("/watches", add_watch, methods=["POST"]),
            Route("/watches/{id:int}/remove", remove_watch, methods=["POST"]),
            Route("/telegram", connect_telegram, methods=["POST"]),
            Route("/telegram/remove", disconnect_telegram, methods=["POST"]),
        ],
        # Another site must not reach this server through a name that resolves to this computer.
        middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=OWN_HOSTS)],
        exception_handlers={HTTPException: problem},
        lifespan=lifespan,
    )


def serve(database: Path, port: int, *, open_browser: bool = True) -> None:
    """Loopback only: this is a personal tool, not a public copy of the operators' prices."""
    address = f"http://127.0.0.1:{port}/"
    try:
        listener = socket.create_server(("127.0.0.1", port))
    except OSError:
        # Started twice: show the page of the first copy.
        print(f"Программа уже запущена: {address}", flush=True)
        if open_browser:
            webbrowser.open(address)
        return
    with closing(Store(database)) as store:
        # The port is ours, so a search still marked as running died with its window.
        store.release_all(RUNNING)
    print(f"Страница поиска: {address}", flush=True)
    print("Закройте это окно или нажмите Ctrl+C, чтобы остановить.", flush=True)
    if open_browser:
        webbrowser.open(address)
    config = uvicorn.Config(create_app(database), log_level="warning")
    uvicorn.Server(config).run(sockets=[listener])


def _page(request: Request, template: str, status: int = 200, **context: object) -> Response:
    return _templates.TemplateResponse(
        request, template, context, status_code=status, headers=SECURITY_HEADERS
    )


async def _posted(request: Request) -> dict[str, str]:
    """A form sent from this page. Another site must not start a search or change settings."""
    origin = request.headers.get("Origin")
    if origin and urlsplit(origin).hostname not in OWN_HOSTS:
        raise HTTPException(403, "Этот запрос пришёл с другого сайта.")
    return dict(parse_qsl((await request.body()).decode("utf-8", errors="replace")))


def _watch(
    filters: Filters,
    trip: Trip,
    hotel_key: str | None,
    hotel: str | None,
    now: datetime | None = None,
) -> Watch:
    return Watch(
        id=0,
        trip=trip,
        hotel_key=hotel_key,
        hotel=hotel,
        min_stars=filters.min_stars,
        min_meal=filters.min_meal,
        confirmed=filters.confirmed,
        max_price=filters.max_price,
        created_at=now or datetime.now(UTC),
    )


def _watch_link(watch: Watch) -> str:
    form = _form(watch.trip)
    wishes = {
        "stars": watch.min_stars,
        "meal": watch.min_meal,
        "max_price": watch.max_price,
        "confirmed": "on" if watch.confirmed else None,
    }
    form |= {name: str(value) for name, value in wishes.items() if value}
    query = urlencode(form)
    return f"/hotel/{quote(watch.hotel_key)}?{query}" if watch.hotel_key else f"/?{query}"


def _defaults() -> Filters:
    first_day = date.today() + timedelta(days=14)
    return Filters("ALA", "AE", first_day, first_day + timedelta(days=6), 7, 7)


def _trip(filters: Filters) -> Trip:
    """What to ask the operators for. Stars, meals and price are filtered here afterwards."""
    default = _defaults()
    first_day = filters.first_day or default.first_day
    assert first_day is not None
    if first_day > date.today() + FARTHEST_DEPARTURE:
        raise HTTPException(400, "Так далеко туры не продают. Выберите вылет в ближайшие два года.")
    last_day = filters.last_day or first_day + timedelta(days=6)
    if last_day < first_day:
        raise HTTPException(400, "Последний день вылета раньше первого.")
    if (last_day - first_day).days >= MAX_DAYS:
        raise HTTPException(400, f"Дней вылета может быть не больше {MAX_DAYS}.")
    shortest = next(n for n in (filters.min_nights, filters.max_nights, 7) if n is not None)
    longest = shortest if filters.max_nights is None else filters.max_nights
    if shortest > longest:
        raise HTTPException(400, f"Ночей от {shortest} до {longest}: числа стоят наоборот.")
    if shortest < 1 or longest > MAX_NIGHTS:
        raise HTTPException(400, f"Ночей может быть от 1 до {MAX_NIGHTS}.")
    return Trip(
        filters.origin, filters.country, first_day, last_day, shortest, longest, filters.party
    )


def _form(trip: Trip) -> dict[str, str]:
    """The search form filled in for a trip."""
    return {
        "origin": trip.origin,
        "country": trip.country,
        "from": trip.first_day.isoformat(),
        "to": trip.last_day.isoformat(),
        "min_nights": str(trip.min_nights),
        "max_nights": str(trip.max_nights),
        "adults": str(trip.party.adults),
        "children": ", ".join(map(str, trip.party.ages)),
    }


def _filters(form: Mapping[str, str]) -> Filters:
    """Reads the search form. An empty field means "any"."""

    def number(name: str) -> int | None:
        typed = form.get(name, "")
        text = "".join(typed.split())
        if text and (not text.isdecimal() or len(text) > 12):
            raise HTTPException(400, f"«{typed.strip()}» не подходит: нужно целое число.")
        return int(text) if text else None

    origin, country = form.get("origin", ""), form.get("country", "")
    if origin not in CITIES or country not in COUNTRIES:
        raise HTTPException(404, "Такого направления нет.")
    meal = form.get("meal") or None
    if meal and meal not in MEALS:
        raise HTTPException(400, f"Питания «{meal}» нет.")
    adults = number("adults")
    if adults is None:
        adults = COUPLE.adults
    if not 1 <= adults <= MAX_ADULTS:
        raise HTTPException(400, f"Взрослых может быть от 1 до {MAX_ADULTS}.")
    try:
        ages = read_ages(form.get("children", ""))
    except ValueError as error:
        raise HTTPException(400, f"Не получилось прочитать возраст: {error}.") from error
    return Filters(
        origin,
        country,
        first_day=_day(form, "from"),
        last_day=_day(form, "to"),
        min_nights=number("min_nights"),
        max_nights=number("max_nights"),
        min_stars=number("stars"),
        min_meal=meal,
        max_price=number("max_price"),
        confirmed="confirmed" in form,
        party=Party(adults, ages),
    )


def _day(form: Mapping[str, str], name: str) -> date | None:
    text = form.get(name, "")
    try:
        return date.fromisoformat(text) if text else None
    except ValueError as error:
        raise HTTPException(400, f"«{text}» не дата.") from error


def _chart(points: list[PricePoint]) -> str:
    """Points of a step line: a price holds until the next one replaces it."""
    prices = [point.price for point in points]
    low, high = min(prices), max(prices)
    step = CHART_WIDTH / len(points)
    corners = []
    for index, price in enumerate(prices):
        y = 2 + (CHART_HEIGHT - 4) * (high - price) / ((high - low) or 1)
        corners += [f"{index * step:.1f},{y:.1f}", f"{(index + 1) * step:.1f},{y:.1f}"]
    return " ".join(corners)
