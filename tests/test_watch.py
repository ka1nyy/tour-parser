import asyncio
import logging
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from samo_site import DAY, Site, Tour
from telegram_bot import CHAT, TOKEN, Bot

from tour_parser import telegram
from tour_parser.models import Trip
from tour_parser.store import News, Store, Watch
from tour_parser.sync import sync
from tour_parser.watch import EVERY, RETRY_AFTER, Schedule, check, send, start

TRIP = Trip("ALA", "AE", DAY, DAY + timedelta(days=1), 7, 7)
SEARCH = Watch(
    id=0,
    trip=TRIP,
    hotel_key=None,
    hotel=None,
    min_stars=None,
    min_meal=None,
    confirmed=False,
    max_price=None,
    created_at=datetime.now(UTC),
)


def hotels(*prices: tuple[str, int]) -> list[Tour]:
    return [Tour(hotel_id=name, cell=f"{name} 4* (Beach)", price=price) for name, price in prices]


def read(store: Store, http: httpx.AsyncClient) -> None:
    asyncio.run(sync(store, http, TRIP, 1, lambda report: None, interval=0))


def told(news: list[News]) -> list[tuple[str, int, int | None, str]]:
    return [(item.hotel, item.price, item.told, item.operator) for item in news]


def now() -> datetime:
    return datetime.now(UTC)


def test_a_search_tells_which_hotels_got_cheaper_and_which_are_new(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site]
) -> None:
    sites["kompas"].tours = hotels(("Coral", 500_000), ("Lagoon", 600_000), ("Palm", 700_000))
    sites["selfie"].tours = hotels(("Coral", 520_000))
    read(store, http)
    assert start(store, SEARCH, now()) is not None
    assert check(store, now()) == []

    # Less than 1% is the exchange rate, and a dearer hotel is no news.
    sites["kompas"].tours = hotels(("Coral", 450_000), ("Lagoon", 597_000), ("Palm", 750_000))
    sites["selfie"].tours = hotels(("Coral", 520_000), ("Reef", 650_000))
    read(store, http)
    news = check(store, now())
    assert told(news) == [("Coral", 450_000, 500_000, "kompas"), ("Reef", 650_000, None, "selfie")]
    assert news[0].check_in == DAY and news[0].meal == "завтрак"
    assert news[0].url.startswith("https://online.kz.kompastour.com/search_tour?")
    assert check(store, now()) == []


def test_a_price_is_told_once_however_it_goes_up_and_down(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site]
) -> None:
    sites["kompas"].tours = hotels(("Coral", 500_000))
    read(store, http)
    start(store, SEARCH, now())
    steps = [
        (450_000, [450_000]),
        (520_000, []),
        (450_000, []),
        (446_000, []),
        (445_000, [445_000]),
    ]
    for price, expected in steps:
        sites["kompas"].tours = hotels(("Coral", price))
        read(store, http)
        assert [item.price for item in check(store, now())] == expected, price


def test_a_hotel_dearer_than_all_known_is_not_new_but_under_a_limit_it_is(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site]
) -> None:
    sites["kompas"].tours = hotels(("Coral", 500_000), ("Lagoon", 600_000))
    read(store, http)
    start(store, SEARCH, now())
    start(store, replace(SEARCH, max_price=900_000), now())
    # Palm has most likely just come into the cheapest hundred that is read.
    sites["kompas"].tours += hotels(("Palm", 800_000), ("Reef", 550_000))
    read(store, http)
    assert [(item.watch_id, item.hotel) for item in check(store, now())] == [
        (1, "Reef"),
        (2, "Reef"),
        (2, "Palm"),
    ]


def test_a_price_limit_tells_only_what_fits_under_it(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site]
) -> None:
    sites["kompas"].tours = hotels(("Coral", 900_000), ("Lagoon", 1_300_000))
    read(store, http)
    start(store, replace(SEARCH, max_price=1_000_000), now())
    sites["kompas"].tours = hotels(("Coral", 900_000), ("Lagoon", 1_100_000))
    read(store, http)
    assert check(store, now()) == []
    sites["kompas"].tours = hotels(("Coral", 880_000), ("Lagoon", 950_000))
    read(store, http)
    assert told(check(store, now())) == [
        ("Coral", 880_000, 900_000, "kompas"),
        ("Lagoon", 950_000, None, "kompas"),
    ]


def test_a_hotel_is_followed_day_by_day(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site]
) -> None:
    second = DAY + timedelta(days=1)
    coral = Tour(hotel_id="1", cell="Coral 4* (Beach)")
    lagoon = Tour(hotel_id="2", cell="Lagoon 4* (Beach)", price=300_000)
    sites["kompas"].tours = [coral, replace(coral, check_in=second, price=520_000), lagoon]
    read(store, http)
    start(store, replace(SEARCH, hotel_key="coral", hotel="Coral"), now())
    sites["kompas"].tours = [coral, replace(coral, check_in=second, price=480_000)]
    sites["kompas"].tours.append(replace(lagoon, price=200_000))
    read(store, http)
    [news] = check(store, now())
    assert (news.hotel, news.check_in, news.price, news.told) == ("Coral", second, 480_000, 520_000)
    # The same day with other meals at the same price is not a new stay.
    sites["kompas"].tours[0] = replace(coral, meal="HB")
    read(store, http)
    assert check(store, now()) == []


def test_a_hotel_that_another_operator_joins_is_not_new(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site]
) -> None:
    sites["kompas"].tours = [Tour(hotel_id="1", cell="Sun Bay Hotel 4* (Beach)")]
    read(store, http)
    start(store, SEARCH, now())
    start(store, replace(SEARCH, hotel_key="sun-bay-hotel", hotel="Sun Bay Hotel"), now())
    # Its key becomes that of the other name.
    sites["selfie"].tours = [Tour(hotel_id="77", cell="Moon (ex. Sun Bay) 4* (Beach)")]
    sites["selfie"].tours[0] = replace(sites["selfie"].tours[0], price=497_000)
    read(store, http)
    assert check(store, now()) == []
    sites["kompas"].tours = [Tour(hotel_id="1", cell="Sun Bay Hotel 4* (Beach)", price=400_000)]
    read(store, http)
    assert [(item.watch_id, item.price) for item in check(store, now())] == [
        (1, 400_000),
        (2, 400_000),
    ]


def test_the_wishes_of_a_watch_are_kept(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site]
) -> None:
    start(store, replace(SEARCH, min_stars=5, min_meal="HB", confirmed=True), now())
    five = Tour(hotel_id="5", cell="Palace 5* (Beach)", meal="HB")
    sites["kompas"].tours = [
        replace(five, meal="BB"),
        replace(five, hotel_id="6", seats="RY"),
        Tour(hotel_id="4", cell="Lagoon 4* (Beach)", meal="AI"),
    ]
    read(store, http)
    assert check(store, now()) == []
    sites["kompas"].tours.append(replace(five, hotel_id="7", cell="Grand 5* (Beach)"))
    read(store, http)
    assert [item.hotel for item in check(store, now())] == ["Grand"]


def test_the_same_watch_is_kept_once_and_can_be_removed(store: Store) -> None:
    number = start(store, SEARCH, now())
    assert number is not None and start(store, SEARCH, now()) is None
    assert start(store, replace(SEARCH, max_price=900_000), now()) is not None
    store.remove_watch(number)
    assert [watch.max_price for watch in store.watches()] == [900_000]


def test_past_days_are_neither_read_nor_checked(store: Store) -> None:
    yesterday = now().astimezone().date() - timedelta(days=1)
    past = replace(SEARCH, trip=replace(TRIP, first_day=yesterday - timedelta(days=3)))
    start(store, replace(past, trip=replace(past.trip, last_day=yesterday)), now())
    # A trip that has begun is read from today on.
    start(store, replace(past, trip=replace(past.trip, last_day=TRIP.last_day)), now())
    trip = Schedule().next(store.watches(), {}, now())
    assert trip == replace(TRIP, first_day=now().astimezone().date())
    assert check(store, now()) == []


def test_a_watched_search_is_read_every_few_hours_and_retried_sooner() -> None:
    schedule, moment = Schedule(), now()
    other = replace(SEARCH, trip=replace(TRIP, origin="NQZ"))
    watches = [SEARCH, replace(SEARCH, max_price=1), other]
    assert schedule.next(watches, {}, moment) == TRIP
    assert schedule.next(watches, {}, moment) == other.trip
    assert schedule.next(watches, {}, moment) is None
    # The first read failed and is tried again; the second one is fresh.
    later = moment + RETRY_AFTER
    assert schedule.next(watches, {other.trip: later}, later) == TRIP
    much_later = moment + EVERY
    assert schedule.next(watches, {TRIP: much_later, other.trip: later}, much_later) is None
    assert (
        schedule.next(watches, {TRIP: much_later, other.trip: later}, later + EVERY) == other.trip
    )


def connected(store: Store, http: httpx.AsyncClient) -> None:
    asyncio.run(telegram.connect(store, http, TOKEN, str(CHAT)))


def test_the_news_go_to_telegram_in_one_message(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site], bot: Bot
) -> None:
    sites["kompas"].tours = hotels(("Coral", 500_000), ("Lagoon", 600_000))
    read(store, http)
    start(store, SEARCH, now())
    start(store, replace(SEARCH, hotel_key="coral", hotel="Coral"), now())
    connected(store, http)
    sites["kompas"].tours = hotels(("Coral", 450_000), ("Lagoon", 600_000), ("Reef", 580_000))
    read(store, http)
    assert len(check(store, now())) == 3
    assert asyncio.run(send(store, http, now())) is None
    greeting, text = bot.texts
    assert greeting == telegram.GREETING
    search, hotel = text.replace("\N{NO-BREAK SPACE}", " ").split("\n\n")
    assert search.startswith("<b>Алматы → ОАЭ, ")
    assert "Coral 4*</a>, " in search and "Reef 4*</a>" in search and "новый вариант" in search
    assert hotel.startswith("<b>Coral: Алматы → ОАЭ")
    assert "450 000 у KOMPAS, дешевле на 50 000 (10%)" in hotel
    assert '<a href="https://online.kz.kompastour.com/search_tour?TOWNFROMINC=11&amp;' in hotel
    assert bot.sent[1]["parse_mode"] == "HTML" and bot.sent[1]["chat_id"] == str(CHAT)
    assert asyncio.run(send(store, http, now())) is None
    assert len(bot.sent) == 2


def test_a_message_that_did_not_go_is_sent_with_the_next_one(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site], bot: Bot
) -> None:
    sites["kompas"].tours = hotels(("Coral", 500_000))
    read(store, http)
    start(store, SEARCH, now())
    connected(store, http)
    bot.status = 429
    for price in (450_000, 400_000):
        sites["kompas"].tours = hotels(("Coral", price))
        read(store, http)
        check(store, now())
        assert "Too Many Requests" in (asyncio.run(send(store, http, now())) or "")
    assert "Too Many Requests" in (store.setting(telegram.PROBLEM) or "")
    bot.status = 200
    assert asyncio.run(send(store, http, now())) is None
    # One line, from the price told last to the price now.
    text = bot.texts[-1].replace("\N{NO-BREAK SPACE}", " ")
    assert text.count("Coral 4*") == 1 and "400 000 у KOMPAS, дешевле на 100 000 (20%)" in text
    assert store.setting(telegram.PROBLEM) is None


@pytest.mark.parametrize(
    ("name", "cut"), [("Hotel", "и ещё 20, все варианты"), ("Grand Hotel " * 12, "и ещё ")]
)
def test_a_long_message_is_cut_where_telegram_would_refuse_it(name: str, cut: str) -> None:
    watches = [replace(SEARCH, id=number) for number in range(1, 6)]
    news = [
        News(n, watch.id, str(n), now(), "kompas", f"{name} {n}", 5, DAY, 7, "AI", n, None, "u")
        for watch in watches
        for n in range(30)
    ]
    text = telegram.message(watches, news)
    assert len(re.sub(r"<[^>]+>", "", text)) <= telegram.LIMIT
    assert text.count(cut) >= 1 and f"{name} 0 5*</a>" in text


def test_connecting_finds_the_chat_and_the_old_news_stay_on_the_page(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site], bot: Bot
) -> None:
    sites["kompas"].tours = hotels(("Coral", 500_000))
    start(store, SEARCH, now())
    read(store, http)
    assert len(check(store, now())) == 1
    chat = asyncio.run(telegram.connect(store, http, f"  {TOKEN} ", ""))
    assert (chat.id, chat.bot) == (str(CHAT), "123456789")
    assert telegram.stored(store) == chat
    assert asyncio.run(send(store, http, now())) is None
    assert bot.texts == [telegram.GREETING]


@pytest.mark.parametrize(
    ("token", "chat", "updates", "problem"),
    [
        ("12345", "", None, "не похоже на токен"),
        ("987654321:AAH" + "y" * 30, "", None, "не узнал токен"),
        (TOKEN, "", [], "Бот ещё не получил от вас сообщений"),
        (TOKEN, "777", None, "Такого чата нет"),
        (TOKEN, "@me", None, "Номер чата — это число"),
    ],
)
def test_a_bot_that_cannot_write_is_not_kept(
    store: Store,
    http: httpx.AsyncClient,
    bot: Bot,
    token: str,
    chat: str,
    updates: list[object] | None,
    problem: str,
) -> None:
    if updates is not None:
        bot.updates = []
    with pytest.raises(telegram.Failed, match=problem):
        asyncio.run(telegram.connect(store, http, token, chat))
    assert telegram.stored(store) is None and bot.sent == []


def test_a_broken_answer_of_telegram_is_named(store: Store) -> None:
    def gateway(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="<html>Bad Gateway</html>")

    broken = httpx.AsyncClient(transport=httpx.MockTransport(gateway))
    with pytest.raises(telegram.Failed, match="Telegram ответил: HTTP 502"):
        asyncio.run(telegram.connect(store, broken, TOKEN, str(CHAT)))


def test_telegram_out_of_reach_is_said_without_the_token(store: Store) -> None:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    offline = httpx.AsyncClient(transport=httpx.MockTransport(unreachable))
    with pytest.raises(telegram.Failed) as failure:
        asyncio.run(telegram.connect(store, offline, TOKEN, ""))
    assert "не отвечает" in str(failure.value) and failure.value.__suppress_context__


def test_the_token_is_never_logged(
    store: Store, http: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    connected(store, http)
    asyncio.run(send(store, http, now()))
    assert "api.telegram.org" in caplog.text and TOKEN not in caplog.text
    assert TOKEN not in repr(telegram.stored(store))
