import asyncio
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import partial

import httpx

from tour_parser.client import REQUEST_INTERVAL, Blocked, PoliteClient, SourceError
from tour_parser.models import OPERATORS, Operator, Stay, Trip
from tour_parser.samo import NotOffered, Search, open_search
from tour_parser.store import Saved, Store

# The reservation outlives a killed process by at most this long; a run never exceeds it.
RUN_LIMIT = timedelta(minutes=10)
BLOCKED_FOR = timedelta(hours=6)
# Prices this young are shown as they are instead of being read again.
REREAD_AFTER = timedelta(hours=1)
RUNNING = "цены уже читаются"


@dataclass(frozen=True, slots=True)
class Reading:
    stays: list[Stay]
    skipped: Counter[str]
    # Days whose list was not read to its end, with the last price that was.
    cuts: dict[date, int]


@dataclass(frozen=True, slots=True)
class Report:
    operator: Operator
    problem: str | None = None
    found: int = 0
    saved: Saved | None = None
    note: str = ""


async def sync(
    store: Store,
    http: httpx.AsyncClient,
    trip: Trip,
    max_pages: int,
    done: Callable[[Report], None],
    interval: float = REQUEST_INTERVAL,
    operators: Sequence[Operator] = OPERATORS,
    day_read: Callable[[Operator, int], None] = lambda operator, days: None,
) -> None:
    """Reads the operators side by side and reports each one as soon as it is finished."""
    answered = False

    async def run(operator: Operator) -> None:
        nonlocal answered
        client = PoliteClient(http, interval)
        report = await _sync_operator(
            store, client, operator, trip, max_pages, partial(day_read, operator)
        )
        answered |= report.problem is None
        done(report)

    async with asyncio.TaskGroup() as group:
        for operator in operators:
            group.create_task(run(operator))
    if answered and len(operators) == len(OPERATORS):
        store.record_search(trip, datetime.now(UTC))


async def _sync_operator(
    store: Store,
    client: PoliteClient,
    operator: Operator,
    trip: Trip,
    max_pages: int,
    day_read: Callable[[int], None],
) -> Report:
    now = datetime.now(UTC)
    if held := store.hold(operator.slug, now, now + RUN_LIMIT, RUNNING):
        return Report(operator, problem=held)
    try:
        async with asyncio.timeout(RUN_LIMIT.total_seconds()):
            search = await open_search(operator, trip, client.get)
            reading = await _read_offers(client, search, max_pages, day_read)
        saved = store.save(
            operator.slug,
            trip,
            reading.stays,
            datetime.now(UTC),
            # A row that could not be read may be a stay that is still on sale.
            complete=not reading.skipped,
            cuts=reading.cuts,
        )
    except NotOffered as missing:
        return Report(operator, note=str(missing))
    except Blocked as error:
        store.replace_hold(operator.slug, datetime.now(UTC) + BLOCKED_FOR, str(error))
        return Report(operator, problem=f"{error}, следующая попытка через 6 часов")
    except SourceError as error:
        return Report(operator, problem=str(error))
    except TimeoutError:
        return Report(operator, problem="не уложился в 10 минут")
    finally:
        store.release(operator.slug, RUNNING)
    notes = ["только самые дешёвые на каждый день"] if reading.cuts else []
    notes += [f"пропущено строк: {count} ({reason})" for reason, count in reading.skipped.items()]
    return Report(operator, found=len(reading.stays), saved=saved, note="; ".join(notes))


async def _read_offers(
    client: PoliteClient, search: Search, max_pages: int, day_read: Callable[[int], None]
) -> Reading:
    cheapest: dict[tuple[object, ...], Stay] = {}
    skipped: Counter[str] = Counter()
    cuts: dict[date, int] = {}
    for offset in range(search.trip.days):
        day = search.trip.first_day + timedelta(days=offset)
        number = last_page = 1
        read_to = 0
        cut = False
        while number <= min(last_page, max_pages):
            html = await client.get(search.operator.search_url, search.query(day, number))
            page = search.read(html)
            skipped.update(page.skipped)
            for stay in page.stays:
                read_to = max(read_to, stay.price)
                known = cheapest.get(stay.identity)
                if known is None or stay.price < known.price:
                    cheapest[stay.identity] = stay
            last_page = max(last_page, page.last_page)
            cut |= page.cut
            number += 1
        if cut or last_page > max_pages:
            cuts[day] = read_to
        day_read(offset + 1)
    return Reading(list(cheapest.values()), skipped, cuts)
