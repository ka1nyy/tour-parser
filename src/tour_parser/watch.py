"""Watches: searches that are read again on their own, and what is news about their prices.

A watch remembers the lowest price it has told about each of its stays. A price is news only when
it is lower than that by at least DROP, or when the stay is new to the watch. So the same price is
never told twice, and a price that goes up and comes back tells nothing.
"""

from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import date, datetime, timedelta

import httpx

from tour_parser import telegram
from tour_parser.compare import cheapest_per_hotel, compare
from tour_parser.models import Trip
from tour_parser.store import News, Offer, Store, Watch
from tour_parser.wording import local_time

# How often a watched search is read while the page is open.
EVERY = timedelta(hours=4)
# After a read that failed: the network may be back sooner than in four hours.
RETRY_AFTER = timedelta(minutes=30)
# The prices are converted into tenge, so the rate of the day alone can move a whole route a little.
DROP = 0.01


def start(store: Store, watch: Watch, now: datetime) -> int | None:
    """Keeps a new watch. Returns None if the same one is kept already.

    The prices it sees now are the ones it compares with: the person has just seen them.
    """
    with store.transaction():
        prices = {item: offer.price for item, offer in _stays(store, watch, now).items()}
        watch_id = store.add_watch(replace(watch, first_price=min(prices.values(), default=None)))
        if watch_id is not None:
            store.remember(watch_id, prices)
    return watch_id


def check(store: Store, now: datetime) -> list[News]:
    """Compares every watch with the prices read so far, and records what is news."""
    found: list[News] = []
    for watch in store.watches():
        if is_over(watch, now):
            continue
        # One transaction per watch: a second copy of the program waits and then sees the news
        # as told, so a price is never told twice.
        with store.transaction():
            told = _told(store, watch)
            dearest = None if watch.max_price else max(told.values(), default=None)
            changes = [
                (item, offer, told.get(item))
                for item, offer in _stays(store, watch, now).items()
                if is_news(offer.price, told.get(item), dearest)
            ]
            found += store.tell(watch.id, changes, now)
    return found


def is_news(price: int, told: int | None, dearest: int | None) -> bool:
    """Whether a price is lower by DROP than the one told, or a new stay is worth telling.

    Args:
        dearest: the dearest price told for any stay of the watch. On busy routes only the
            cheapest offers of a day are read, so a stay dearer than all has usually just come
            into that list. None when anything new is news: under a price limit, or at first.
    """
    if told is None:
        return dearest is None or price <= dearest
    return told - price >= told * DROP


def is_over(watch: Watch, now: datetime) -> bool:
    return watch.trip.last_day < _today(now)


def trip_to_read(watch: Watch, now: datetime) -> Trip:
    """The days of the watch that have not passed yet."""
    return replace(watch.trip, first_day=max(watch.trip.first_day, _today(now)))


def trips(watches: Iterable[Watch], now: datetime) -> list[Trip]:
    """What to read for the watches, each search once."""
    return list(
        dict.fromkeys(trip_to_read(watch, now) for watch in watches if not is_over(watch, now))
    )


def cheapest(store: Store, watch: Watch, now: datetime) -> Offer | None:
    """The cheapest offer that fits the watch now."""
    return min(_stays(store, watch, now).values(), key=lambda offer: offer.price, default=None)


class Schedule:
    """Which watched search the page reads next: one at a time, each one every EVERY."""

    def __init__(self) -> None:
        self._tried: dict[Trip, datetime] = {}

    def next(
        self, watches: Iterable[Watch], read: Mapping[Trip, datetime], now: datetime
    ) -> Trip | None:
        for trip in trips(watches, now):
            last, tried = read.get(trip), self._tried.get(trip)
            if (last is None or now - last >= EVERY) and (
                tried is None or now - tried >= RETRY_AFTER
            ):
                self._tried[trip] = now
                return trip
        return None


async def update(
    store: Store, http: httpx.AsyncClient, now: datetime
) -> tuple[list[News], str | None]:
    """What follows every read: the news, and why they could not be sent to Telegram, if so."""
    news = check(store, now)
    return news, await send(store, http, now)


async def send(store: Store, http: httpx.AsyncClient, now: datetime) -> str | None:
    """Sends all the news not sent yet in one message. Returns why it did not go."""
    chat = telegram.stored(store)
    if chat is None:
        return None
    news = store.take_unsent()
    if not news:
        return None
    sent = False
    try:
        await telegram.send(http, chat, telegram.message(store.watches(), news))
        sent = True
    except telegram.Failed as error:
        store.put_settings({telegram.PROBLEM: f"{local_time(now)}: {error}"})
        return str(error)
    finally:
        if not sent:  # Also when the program is closed while the message is on its way.
            store.return_unsent(news)
    store.drop_settings(telegram.PROBLEM)
    return None


def _stays(store: Store, watch: Watch, now: datetime) -> dict[str, Offer]:
    """The cheapest offer of each stay the watch tells about, cheapest first.

    A watch on a hotel tells about each of its days; a watch on a search, about each hotel.
    """
    keys = store.current_keys(watch.trip.country)
    hotel = watch.hotel_key and keys.get(watch.hotel_key, watch.hotel_key)
    rows = compare(store.offers(watch.filters, now, hotel), max_price=watch.max_price)
    if not hotel:
        return {row.best.hotel_key: row.best for row in cheapest_per_hotel(rows)}
    days: dict[str, Offer] = {}
    for row in rows:
        days.setdefault(_day_of_hotel(row.best), row.best)
    return days


def _told(store: Store, watch: Watch) -> dict[str, int]:
    told = store.told(watch.id)
    if watch.hotel_key:
        return told
    # A hotel gets another key when an operator with another name joins it.
    keys = store.current_keys(watch.trip.country)
    current: dict[str, int] = {}
    for key, price in told.items():
        now_key = keys.get(key, key)
        current[now_key] = min(price, current.get(now_key, price))
    return current


def _day_of_hotel(offer: Offer) -> str:
    # Not the meals: between two meal plans at one price, operators pick another one each time.
    return f"{offer.check_in}/{offer.nights}/{offer.hotel_nights}"


def _today(now: datetime) -> date:
    return now.astimezone().date()
