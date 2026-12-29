import argparse
import asyncio
import getpass
import os
import re
import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from io import TextIOWrapper
from pathlib import Path

import httpx
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from tour_parser import telegram
from tour_parser.client import REQUEST_INTERVAL, new_http
from tour_parser.compare import Comparison, cheapest_per_hotel, compare, other_names, sellers
from tour_parser.hotels import hotel_key
from tour_parser.market import Market
from tour_parser.models import (
    FARTHEST_DEPARTURE,
    MAX_DAYS,
    MAX_NIGHTS,
    MEAL_NAMES,
    MEALS,
    OPERATORS,
    Operator,
    Trip,
)
from tour_parser.party import COUPLE, MAX_ADULTS, Party, ages_text, read_ages
from tour_parser.places import CITIES, COUNTRIES
from tour_parser.reader import outcome
from tour_parser.store import Filters, News, Store, Watch
from tour_parser.sync import REREAD_AFTER, Report, sync
from tour_parser.watch import cheapest, is_over, start, trip_to_read, trips, update
from tour_parser.web import serve
from tour_parser.wording import (
    conditions,
    flight_beside,
    local_time,
    money,
    news_hotel,
    news_rest,
    promise,
    room_beside,
    short_day,
    surcharge,
    thousands,
    watch_title,
    watch_wishes,
)

PORT = 8790
NOTHING_WATCHED = "Программа ни за чем не следит. Как добавить: tour-parser watch add --help"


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
    _add_trip(reading)
    reading.add_argument(
        "--pages", type=_number(1, 5), default=1, help="сколько страниц по 100 туров читать на день"
    )
    reading.set_defaults(run=_sync)

    search = commands.add_parser("search", help="сравнить прочитанные цены")
    _add_route(search)
    search.add_argument("--from", dest="first_day", type=_day)
    search.add_argument("--to", dest="last_day", type=_day)
    search.add_argument("--nights", type=_nights, default=(None, None), help="7 или 7-10")
    _add_wishes(search)
    search.add_argument(
        "--shared", action="store_true", help="только общее для нескольких операторов"
    )
    search.add_argument(
        "--same-flight", action="store_true", help="только один рейс у нескольких операторов"
    )
    search.add_argument("--limit", type=_number(1, 1000), default=20)
    search.set_defaults(run=_search)

    watching = commands.add_parser("watch", help="сообщить, когда тур подешевеет")
    watching.set_defaults(run=_watch_list)
    actions = watching.add_subparsers(metavar="действие")
    adding = actions.add_parser(
        "add",
        help="следить за поиском",
        description="Программа сообщит, когда отель из поиска подешевеет хотя бы на 1% или "
        "появится новый. С --max-price — только о вариантах не дороже этой суммы.",
    )
    _add_trip(adding)
    _add_wishes(adding, price="сообщить о вариантах не дороже, тенге за всех")
    adding.add_argument("--hotel", help="следить за одним отелем, по дням: его название")
    adding.set_defaults(run=_watch_add)
    actions.add_parser("list", help="за чем программа следит").set_defaults(run=_watch_list)
    removing = actions.add_parser("remove", help="перестать следить")
    removing.add_argument("number", type=int, help="номер из tour-parser watch list")
    removing.set_defaults(run=_watch_remove)
    running = actions.add_parser("run", help="прочитать цены и сообщить новости, например из cron")
    running.add_argument(
        "--quiet",
        action="store_true",
        help="печатать только новости и ошибки: cron присылает письмо, если что-то напечатано",
    )
    running.set_defaults(run=_watch_run)
    bot = actions.add_parser(
        "telegram", help="подключить бота Telegram без страницы, токен спросит программа"
    )
    bot.add_argument("--off", action="store_true", help="больше не присылать новости в Telegram")
    bot.set_defaults(run=_watch_telegram)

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


def _add_trip(parser: argparse.ArgumentParser) -> None:
    _add_route(parser)
    parser.add_argument(
        "--from",
        dest="first_day",
        type=_day,
        help="первый день вылета, обычно через две недели",
    )
    parser.add_argument(
        "--days", type=_number(1, MAX_DAYS), default=7, help=f"дней вылета, до {MAX_DAYS}"
    )
    parser.add_argument("--nights", type=_nights, default=(7, 7), help="7 или 7-10")


def _add_wishes(parser: argparse.ArgumentParser, price: str = "тенге за всех") -> None:
    parser.add_argument("--stars", type=_number(1, 5), help="не меньше")
    parser.add_argument("--meal", type=str.upper, choices=MEALS, help="не хуже")
    parser.add_argument("--max-price", type=_number(1, 10**12), help=price)
    parser.add_argument("--confirmed", action="store_true", help="только с подтверждёнными местами")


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


def _trip(arguments: argparse.Namespace) -> Trip:
    first_day = arguments.first_day or date.today() + timedelta(days=14)
    return Trip(
        arguments.origin,
        arguments.country,
        first_day=first_day,
        last_day=first_day + timedelta(days=arguments.days - 1),
        min_nights=arguments.nights[0],
        max_nights=arguments.nights[1],
        party=Party(arguments.adults, arguments.children),
    )


def _sync(arguments: argparse.Namespace) -> int:
    trip = _trip(arguments)
    reports: list[Report] = []

    async def run(store: Store) -> str | None:
        async with new_http() as http:
            await _read(store, http, trip, arguments.pages, reports)
            return _tell(store, *await update(store, http, datetime.now(UTC)))

    with closing(Store(arguments.db)) as store:
        sending = asyncio.run(run(store))
    return 1 if sending or all(report.problem for report in reports) else 0


async def _read(
    store: Store,
    http: httpx.AsyncClient,
    trip: Trip,
    pages: int,
    reports: list[Report],
    *,
    quiet: bool = False,
) -> None:
    if not quiet:
        print(_route(trip), flush=True)

    def done(report: Report) -> None:
        reports.append(report)
        if report.problem or not quiet:
            prefix = f"{_route(trip)}: " if quiet else ""
            print(f"{prefix}{report.operator.name:<14}{outcome(report)}", flush=True)

    await sync(store, http, trip, pages, done)


def _route(trip: Trip) -> str:
    return (
        f"{CITIES[trip.origin]} → {COUNTRIES[trip.country]}, "
        f"{short_day(trip.first_day)} – {short_day(trip.last_day)}, на {trip.party}"
    )


def _tell(store: Store, news: list[News], sending: str | None) -> str | None:
    """Prints the news of the watches, and what went wrong with Telegram."""
    for watch in store.watches():
        found = [item for item in news if item.watch_id == watch.id]
        if found:
            print(f"\n{watch.id}. {watch_title(watch)}")
        for item in sorted(found, key=lambda item: item.price):
            print(f"   {news_hotel(item)}{news_rest(item)}\n   {item.url}")
    if sending:
        print(f"Сообщение в Telegram не ушло. {sending}", file=sys.stderr)
    return sending


def _watch_add(arguments: argparse.Namespace) -> int | str:
    now = datetime.now(UTC)
    watch = Watch(
        id=0,
        trip=_trip(arguments),
        hotel_key=None,
        hotel=None,
        min_stars=arguments.stars,
        min_meal=arguments.meal,
        confirmed=arguments.confirmed,
        max_price=arguments.max_price,
        created_at=now,
    )
    with closing(Store(arguments.db)) as store:
        if arguments.hotel:
            found = _find_hotel(store.hotels(arguments.country), arguments.hotel)
            if isinstance(found, str):
                return found
            watch = replace(watch, hotel=found[0], hotel_key=found[1])
        number = start(store, watch, now)
        if number is None:
            print("За этим поиском программа уже следит: tour-parser watch list")
            return 0
        _print_watch(store, replace(watch, id=number), now)
    return 0


def _watch_list(arguments: argparse.Namespace) -> int:
    now = datetime.now(UTC)
    with closing(Store(arguments.db)) as store:
        watches = store.watches()
        if not watches:
            print(NOTHING_WATCHED)
        for watch in watches:
            _print_watch(store, watch, now)
            for item in store.news(watch.id, 3):
                print(f"   {local_time(item.found_at)}: {news_hotel(item)}{news_rest(item)}")
    return 0


def _find_hotel(hotels: dict[str, str], typed: str) -> tuple[str, str] | str:
    """The hotel whose name has every word typed, as (name, key), or why there is none."""
    typed_key = hotel_key(typed)
    words = set(typed_key.split("-"))
    fitting = {
        name: key for name, key in hotels.items() if words <= set(hotel_key(name).split("-"))
    }
    exact = {key for name, key in fitting.items() if hotel_key(name) == typed_key}
    keys = exact or set(fitting.values())
    if len(keys) == 1:
        [key] = keys
        return next(name for name, other in fitting.items() if other == key), key
    if not keys:
        return f"В прочитанных ценах нет отеля «{typed}». Сначала прочитайте их: tour-parser sync"
    names = ", ".join(sorted(fitting)[:5])
    return f"Под «{typed}» подходят разные отели: {names}. Уточните название."


def _print_watch(store: Store, watch: Watch, now: datetime) -> None:
    print(f"{watch.id}. {watch_title(watch)}")
    rule = promise(hotel=watch.hotel_key is not None, max_price=watch.max_price)
    print("   " + ". ".join(filter(None, [watch_wishes(watch), rule])))
    if is_over(watch, now):
        print("   Эти дни уже прошли.")
    elif found := cheapest(store, watch, now):
        operator = next(op.name for op in OPERATORS if op.slug == found.operator)
        before = watch.first_price
        since = (
            f" В начале слежения было от {money(before)}."
            if before not in (None, found.price)
            else ""
        )
        print(f"   Сейчас от {money(found.price)} у {operator}, {found.hotel}.{since}")
    elif trip_to_read(watch, now) in store.searches(now):
        print("   Сейчас ничего не подходит.")
    else:
        print("   Свежих цен нет, их прочитает tour-parser watch run.")


def _watch_remove(arguments: argparse.Namespace) -> int | str:
    with closing(Store(arguments.db)) as store:
        if arguments.number not in {watch.id for watch in store.watches()}:
            return f"Слежения с номером {arguments.number} нет: tour-parser watch list"
        store.remove_watch(arguments.number)
    return 0


def _watch_telegram(arguments: argparse.Namespace) -> int | str:
    with closing(Store(arguments.db)) as store:
        if arguments.off:
            telegram.disconnect(store)
            print("Новости больше не приходят в Telegram.")
            return 0
        # Asked for, not taken as an argument: an argument stays in the shell history.
        token = getpass.getpass("Токен бота от @BotFather (не будет виден): ")
        chat_id = input("Номер чата (Enter, и программа найдёт его сама): ")

        async def connect() -> telegram.Chat:
            async with new_http() as http:
                return await telegram.connect(store, http, token, chat_id)

        try:
            chat = asyncio.run(connect())
        except telegram.Failed as error:
            return str(error)
    print(f"Подключено: бот {chat.bot}, чат {chat.id}. Первое сообщение уже в чате.")
    return 0


def _watch_run(arguments: argparse.Namespace) -> int:
    """Reads what the watches need, one search after another, and tells the news."""
    reports: list[Report] = []

    async def run(store: Store) -> str | None:
        now = datetime.now(UTC)
        read = store.searches(now)
        async with new_http() as http:
            for number, trip in enumerate(trips(store.watches(), now)):
                if (last := read.get(trip)) and now - last < REREAD_AFTER:
                    if not arguments.quiet:
                        print(f"{_route(trip)}: цены от {local_time(last)}, читать снова рано")
                    continue
                if number:
                    await asyncio.sleep(REQUEST_INTERVAL)
                await _read(store, http, trip, 1, reports, quiet=arguments.quiet)
            news, sending = await update(store, http, datetime.now(UTC))
        if not news and not arguments.quiet:
            print("Новостей нет.")
        return _tell(store, news, sending)

    with closing(Store(arguments.db)) as store:
        if not store.watches():
            if not arguments.quiet:
                print(NOTHING_WATCHED)
            return 0
        sending = asyncio.run(run(store))
    failed = reports and all(report.problem for report in reports)
    return 1 if sending or failed else 0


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
