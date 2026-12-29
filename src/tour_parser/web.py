import socket
import webbrowser
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager, closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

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
from tour_parser.store import Filters, PricePoint, Store
from tour_parser.sync import RUNNING
from tour_parser.wording import (
    conditions,
    flight,
    flight_beside,
    local_time,
    long_day,
    money,
    nights,
    room_beside,
    short_day,
    surcharge,
    thousands,
    weekday,
)

ROWS_SHOWN = 100
REREAD_AFTER = timedelta(hours=1)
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
)
_templates.env.globals.update(
    meals=MEALS,
    meal_names=MEAL_NAMES,
    cities=CITIES,
    countries=COUNTRIES,
    operators=OPERATORS,
    max_adults=MAX_ADULTS,
    conditions=conditions,
    flight_beside=flight_beside,
    room_beside=room_beside,
    other_names=other_names,
)


def create_app(database: Path, reader: Reader | None = None) -> Starlette:
    reading = reader or Reader(database)

    def store() -> closing[Store]:
        return closing(Store(database))

    def index(request: Request) -> Response:
        now = datetime.now(UTC)
        if not request.query_params:
            with store() as index:
                return _page(request, "start.html", form=_defaults(), searches=index.searches(now))
        query = dict(request.query_params)
        filters = _filters(query)
        trip = _trip(filters)
        with store() as index:
            offers = index.offers(filters, now)
            market = Market(index.offers(filters.route, now), index.cuts(filters, now))
            finished = index.searches(now).get(trip)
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
        )

    async def search(request: Request) -> Response:
        """Reads the prices that were not read a moment ago, and shows the results page."""
        origin = request.headers.get("Origin")
        if origin and urlsplit(origin).hostname not in OWN_HOSTS:
            raise HTTPException(403, "Этот поиск запущен с другого сайта.")
        form = dict(parse_qsl((await request.body()).decode("utf-8", errors="replace")))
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
        rows = sorted(
            compare(offers, max_price=filters.max_price),
            key=lambda row: (row.best.check_in, row.best.price),
        )
        if not rows:
            raise HTTPException(404, "На этот отель сейчас нет предложений.")
        return _page(
            request,
            "hotel.html",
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

    def problem(request: Request, error: Exception) -> Response:
        assert isinstance(error, HTTPException)
        message = "Такой страницы нет." if error.detail == "Not Found" else error.detail
        return _page(request, "problem.html", status=error.status_code, message=message)

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        yield
        reading.stop()

    return Starlette(
        routes=[
            Route("/", index),
            Route("/search", search, methods=["POST"]),
            Route("/hotel/{key}", hotel),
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
