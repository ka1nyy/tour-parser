import argparse
import asyncio
import os
import re
import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from io import TextIOWrapper
from pathlib import Path

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from tour_parser.client import new_http
from tour_parser.compare import Comparison, cheapest_per_hotel, compare, other_names, sellers
from tour_parser.market import Market
from tour_parser.models import (
    FARTHEST_DEPARTURE,
    MAX_DAYS,
    MAX_NIGHTS,
    MEAL_NAMES,
    MEALS,
    Operator,
    Trip,
)
from tour_parser.party import COUPLE, MAX_ADULTS, Party, ages_text, read_ages
from tour_parser.places import CITIES, COUNTRIES
from tour_parser.reader import outcome
from tour_parser.store import Filters, Store
from tour_parser.sync import Report, sync
from tour_parser.web import serve
from tour_parser.wording import (
    conditions,
    flight_beside,
    money,
    room_beside,
    short_day,
    surcharge,
    thousands,
)

PORT = 8790


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper):  # Windows pipes may lack "→"
            stream.reconfigure(errors="replace")
    arguments = _parser().parse_args()
    arguments.db = arguments.db or _default_database()
    try:
        code = arguments.run(arguments)
    except KeyboardInterrupt:
        code = 130
    except sqlite3.Error as error:
        code = f"{arguments.db}: {error}"
    sys.exit(code)


def _default_database() -> Path:
    """A file in the user's own data folder, wherever the program was started from."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    folder = base / "tour-parser"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "tours.db"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tour-parser",
        description="Цены на туры у разных операторов рядом. Без команды открывает страницу "
        "поиска в браузере.",
    )
    parser.add_argument("--db", type=Path, help="где хранить цены")
    parser.set_defaults(run=_serve, port=PORT, browser=True)
    commands = parser.add_subparsers(metavar="команда")

    reading = commands.add_parser("sync", help="прочитать цены у операторов")
    _add_route(reading)
    reading.add_argument(
        "--from",
        dest="first_day",
        type=_day,
        help="первый день вылета, обычно через две недели",
    )
    reading.add_argument(
        "--days", type=_number(1, MAX_DAYS), default=7, help=f"дней вылета, до {MAX_DAYS}"
    )
    reading.add_argument("--nights", type=_nights, default=(7, 7), help="7 или 7-10")
    reading.add_argument(
        "--pages", type=_number(1, 5), default=1, help="сколько страниц по 100 туров читать на день"
    )
    reading.set_defaults(run=_sync)

    search = commands.add_parser("search", help="сравнить прочитанные цены")
    _add_route(search)
    search.add_argument("--from", dest="first_day", type=_day)
    search.add_argument("--to", dest="last_day", type=_day)
    search.add_argument("--nights", type=_nights, default=(None, None), help="7 или 7-10")
    search.add_argument("--stars", type=_number(1, 5), help="не меньше")
    search.add_argument("--meal", type=str.upper, choices=MEALS, help="не хуже")
    search.add_argument("--max-price", type=_number(1, 10**12), help="тенге за всех")
    search.add_argument(
        "--shared", action="store_true", help="только общее для нескольких операторов"
    )
    search.add_argument(
        "--same-flight", action="store_true", help="только один рейс у нескольких операторов"
    )
    search.add_argument("--confirmed", action="store_true", help="только с подтверждёнными местами")
    search.add_argument("--limit", type=_number(1, 1000), default=20)
    search.set_defaults(run=_search)

    page = commands.add_parser("serve", help="страница поиска на другом порту или без браузера")
    page.add_argument("--port", type=_number(1, 65535), default=PORT)
    page.add_argument("--no-browser", dest="browser", action="store_false")
    return parser


def _add_route(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "origin", type=str.upper, choices=CITIES, metavar="откуда", help=_list(CITIES)
    )
    parser.add_argument(
        "country", type=str.upper, choices=COUNTRIES, metavar="куда", help=_list(COUNTRIES)
    )
    parser.add_argument(
        "--adults",
        type=_number(1, MAX_ADULTS),
        default=COUPLE.adults,
        help=f"взрослых, до {MAX_ADULTS}",
    )
    parser.add_argument("--children", type=_ages, default=(), help="возраст детей: 7 или 3,7")


def _list(places: dict[str, str]) -> str:
    return ", ".join(f"{code} {name}" for code, name in places.items())


def _day(text: str) -> date:
    try:
        day = date.fromisoformat(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"«{text}» не дата, нужно как 2027-01-31") from error
    if day < date.today():
        raise argparse.ArgumentTypeError(f"{day} уже прошло")
    if day > date.today() + FARTHEST_DEPARTURE:
        raise argparse.ArgumentTypeError(f"{day} слишком далеко, нужно не дальше двух лет")
    return day


def _number(low: int, high: int) -> Callable[[str], int]:
    def parse(text: str) -> int:
        if not text.isdecimal() or not low <= int(text) <= high:
            raise argparse.ArgumentTypeError(f"«{text}» не подходит, нужно от {low} до {high}")
        return int(text)

    return parse


def _ages(text: str) -> tuple[int, ...]:
    try:
        return read_ages(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _nights(text: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d{1,2})(?:-(\d{1,2}))?", text)
    if not match:
        raise argparse.ArgumentTypeError(f"«{text}» не подходит, нужно 7 или 7-10")
    shortest, longest = int(match[1]), int(match[2] or match[1])
    if shortest > longest:
        raise argparse.ArgumentTypeError(f"в «{text}» первое число больше второго")
    if shortest < 1 or longest > MAX_NIGHTS:
        raise argparse.ArgumentTypeError(f"ночей может быть от 1 до {MAX_NIGHTS}")
    return shortest, longest


def _sync(arguments: argparse.Namespace) -> int:
    first_day = arguments.first_day or date.today() + timedelta(days=14)
    trip = Trip(
        arguments.origin,
        arguments.country,
        first_day=first_day,
        last_day=first_day + timedelta(days=arguments.days - 1),
        min_nights=arguments.nights[0],
        max_nights=arguments.nights[1],
        party=Party(arguments.adults, arguments.children),
    )

    print(
        f"{CITIES[trip.origin]} → {COUNTRIES[trip.country]}, "
        f"{short_day(trip.first_day)} – {short_day(trip.last_day)}, на {trip.party}",
        flush=True,
    )
    reports: list[Report] = []

    def done(report: Report) -> None:
        reports.append(report)
        print(f"{report.operator.name:<14}{outcome(report)}", flush=True)

    async def run(store: Store) -> None:
        async with new_http() as http:
            await sync(store, http, trip, arguments.pages, done)

    with closing(Store(arguments.db)) as store:
        asyncio.run(run(store))
    return 1 if all(report.problem for report in reports) else 0


def _search(arguments: argparse.Namespace) -> int:
    if arguments.first_day and arguments.last_day and arguments.last_day < arguments.first_day:
        sys.exit("--to раньше, чем --from")
    filters = Filters(
        arguments.origin,
        arguments.country,
        first_day=arguments.first_day,
        last_day=arguments.last_day,
        min_nights=arguments.nights[0],
        max_nights=arguments.nights[1],
        min_stars=arguments.stars,
        min_meal=arguments.meal,
        max_price=arguments.max_price,
        confirmed=arguments.confirmed,
        party=Party(arguments.adults, arguments.children),
    )
    now = datetime.now(UTC)
    with closing(Store(arguments.db)) as store:
        offers = store.offers(filters, now)
        market = Market(store.offers(filters.route, now), store.cuts(filters, now))
    stays = compare(
        offers,
        shared_only=arguments.shared,
        same_flight=arguments.same_flight,
        max_price=filters.max_price,
    )
    rows = cheapest_per_hotel(stays)
    console = Console()
    if not rows:
        party = filters.party
        command = f"tour-parser sync {filters.origin} {filters.country}"
        if party.adults != COUPLE.adults:
            command += f" --adults {party.adults}"
        if party.ages:
            command += f" --children {ages_text(party.ages)}"
        console.print(f"Ничего нет. Прочитать цены: {command}")
        return 0
    table = Table("отель", "заезд", "ночей", "питание")
    table.columns[1].no_wrap = True
    columns = sellers(rows)
    for operator in columns:
        table.add_column(operator.name, justify="right")
    for row in rows[: arguments.limit]:
        best = row.best
        names = [f"{best.hotel} {best.stars}*" if best.stars else best.hotel]
        for name, operators in other_names(best.hotel, row.offers.values()).items():
            names.append(f"{operators}: {name}")
        table.add_row(
            escape("\n".join(names)),
            short_day(best.check_in),
            str(best.nights),
            MEAL_NAMES[best.meal] if best.meal else escape(best.meal_text),
            *(_price(row, operator, market) for operator in columns),
        )
    console.print(table)
    console.print(
        f"Отелей: {len(rows)}, вариантов: {len(stays)}. "
        f"Цены за {filters.party} с перелётом, в тенге."
    )
    for extra in market.surcharges({stay.best.check_in for stay in stays}):
        if extra.operator in columns:
            console.print(surcharge(extra))
    return 0


def _price(row: Comparison, operator: Operator, market: Market) -> str:
    offer = row.offers.get(operator.slug)
    if offer is None:
        read_up_to = market.read_up_to(row, operator)
        if read_up_to is None:
            return ""
        unread = "не прочитано" + (f"\nдороже {thousands(read_up_to)}" if read_up_to else "")
        return f"[dim]{unread}[/]"
    price = money(offer.price)
    notes = [flight_beside(row, offer), room_beside(row, offer), conditions(offer)]
    if offer is row.best:
        price = f"[bold]{price}[/]"
        if saving := market.saving(offer):
            price = f"[green]{price}[/]"
            notes.insert(0, f"дешевле обычного на {thousands(saving)}")
    return "\n".join([price, *(f"[dim]{note}[/]" for note in notes if note)])


def _serve(arguments: argparse.Namespace) -> int:
    serve(arguments.db, arguments.port, open_browser=arguments.browser)
    return 0
