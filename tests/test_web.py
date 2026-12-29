import asyncio
import re
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from samo_site import DAY as SITE_DAY
from samo_site import Site, Tour
from starlette.testclient import TestClient
from telegram_bot import CHAT, TOKEN, Bot

from tour_parser import telegram
from tour_parser.models import Stay, Trip
from tour_parser.party import Party
from tour_parser.reader import Reader
from tour_parser.store import Store
from tour_parser.watch import Schedule
from tour_parser.web import create_app, serve
from tour_parser.wording import nights

NOW = datetime.now(UTC)
DAY = date(2027, 1, 6)
TRIP = Trip("ALA", "AE", DAY, DAY, 7, 7)
STAY = Stay(
    hotel_id="1",
    hotel="Sun <b>Bay</b>",
    stars=4,
    area="Beach",
    check_in=DAY,
    nights=7,
    hotel_nights=7,
    meal="BB",
    meal_text="BB",
    room="Attic",
    on_request=True,
    departure="03:00",
    programme="Coast (block Sky Air)",
    price=500_000,
    url="https://op/1",
)


ROUTE = {"origin": "ALA", "country": "AE"}
FORM = {**ROUTE, "from": "2027-01-06", "to": "2027-01-06", "min_nights": "7", "max_nights": "7"}


@pytest.fixture
def reader(
    tmp_path: Path, connect: Callable[[], httpx.AsyncClient], monkeypatch: pytest.MonkeyPatch
) -> Reader:
    monkeypatch.setattr("tour_parser.client.asyncio.sleep", _no_sleep)
    return Reader(tmp_path / "tours.db", connect)


async def _no_sleep(_: float) -> None: ...


def wait(reader: Reader, trip: Trip) -> None:
    deadline = time.monotonic() + 5
    while reader.is_reading(trip):
        assert time.monotonic() < deadline
        time.sleep(0.005)


@pytest.fixture
def client(tmp_path: Path, reader: Reader, connect: Callable[[], httpx.AsyncClient]) -> TestClient:
    app = create_app(tmp_path / "tours.db", reader, connect)
    return TestClient(app, base_url="http://127.0.0.1")


@pytest.fixture
def filled(store: Store, client: TestClient) -> TestClient:
    earlier = replace(STAY, price=610_000, room="Suite")
    store.save("kompas", TRIP, [earlier], NOW - timedelta(hours=2), complete=True)
    store.save("kompas", TRIP, [STAY], NOW, complete=True)
    store.save("selfie", TRIP, [replace(STAY, price=700_000)], NOW, complete=True)
    store.record_search(TRIP, NOW)
    return client


def plain(page: str) -> str:
    return page.replace("\N{NO-BREAK SPACE}", " ")


def test_the_first_page_has_a_form_and_the_searches_already_made(client: TestClient) -> None:
    page = client.get("/").text
    assert "Найти туры" in page and "Уже найдено" not in page


def test_a_search_already_made_can_be_opened_again(filled: TestClient) -> None:
    page = filled.get("/").text
    assert "Алматы → ОАЭ, 6 янв – 6 янв" in page
    link = page.split('<li><a href="')[1].split('"')[0].replace("&amp;", "&")
    assert "500 000" in plain(filled.get(link).text)


def test_the_button_reads_the_prices(
    client: TestClient, reader: Reader, sites: dict[str, Site]
) -> None:
    sites["kompas"].tours = [Tour(price=600_000)]
    sites["selfie"].countries = {"Турция": "1"}
    form = {**FORM, "from": SITE_DAY.isoformat(), "to": SITE_DAY.isoformat()}
    assert client.post("/search", data=form).status_code == 200
    wait(reader, replace(TRIP, first_day=SITE_DAY, last_day=SITE_DAY))
    page = client.get("/", params=form).text
    assert "600 000" in plain(page) and "вариантов: 1" in page
    assert "«ОАЭ» нет в форме поиска" in page
    assert 'http-equiv="refresh"' not in page


def test_the_page_refreshes_itself_while_prices_are_read(
    client: TestClient, reader: Reader
) -> None:
    reader._waiting.add(TRIP)
    reader._reports[TRIP] = {}
    page = client.get("/", params=FORM).text
    assert 'http-equiv="refresh"' in page and page.count("ждёт своей очереди") == 5
    reader._current = TRIP
    reader._days_read["kompas"] = 1
    page = client.get("/", params=FORM).text
    assert page.count("читаю, дней: 0 из 1") == 4 and page.count("читаю, дней: 1 из 1") == 1


def test_fresh_prices_are_not_read_again(
    client: TestClient, store: Store, sites: dict[str, Site], reader: Reader
) -> None:
    trip = replace(TRIP, first_day=SITE_DAY, last_day=SITE_DAY)
    form = {**FORM, "from": SITE_DAY.isoformat(), "to": SITE_DAY.isoformat(), "stars": "5"}
    store.record_search(trip, NOW - timedelta(minutes=50))
    client.post("/search", data=form)
    assert not reader.is_reading(trip) and not sites["kompas"].requests
    store.record_search(trip, NOW - timedelta(minutes=70))
    client.post("/search", data=form)
    wait(reader, replace(TRIP, first_day=SITE_DAY, last_day=SITE_DAY))
    assert sites["kompas"].requests


def test_searching_again_asks_only_those_who_did_not_answer(
    client: TestClient, reader: Reader, sites: dict[str, Site], store: Store
) -> None:
    sites["kompas"].status = 500
    form = {**FORM, "from": SITE_DAY.isoformat(), "to": SITE_DAY.isoformat()}
    trip = replace(TRIP, first_day=SITE_DAY, last_day=SITE_DAY)
    client.post("/search", data=form)
    wait(reader, trip)
    assert "HTTP 500" in client.get("/", params=form).text
    first_read = store.searches(NOW)[trip]
    for site in sites.values():
        site.requests.clear()
    sites["kompas"].status = 200
    client.post("/search", data=form)
    wait(reader, trip)
    assert sites["kompas"].requests and not sites["selfie"].requests
    assert "HTTP 500" not in client.get("/", params=form).text
    # The other prices are as old as they were.
    assert store.searches(NOW)[trip] == first_read


def test_closing_the_program_stops_the_search(
    tmp_path: Path, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = threading.Event()

    async def never(_: httpx.Request) -> httpx.Response:
        asked.set()
        await asyncio.sleep(3600)
        raise AssertionError

    silent = httpx.AsyncClient(transport=httpx.MockTransport(never))
    reader = Reader(tmp_path / "tours.db", lambda: silent)
    reader.start(TRIP)
    assert asked.wait(5)
    reader.stop()
    wait(reader, TRIP)
    # The next start may read at once.
    assert store.hold("kompas", NOW, NOW + timedelta(minutes=1), "x") is None


def test_a_second_copy_opens_the_page_of_the_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    opened: list[str] = []
    monkeypatch.setattr("tour_parser.web.webbrowser.open", opened.append)
    with socket.create_server(("127.0.0.1", 0)) as first:
        port = first.getsockname()[1]
        serve(tmp_path / "tours.db", port)
    assert opened == [f"http://127.0.0.1:{port}/"]
    assert "уже запущена" in capsys.readouterr().out


def test_other_sites_cannot_start_a_search(client: TestClient, sites: dict[str, Site]) -> None:
    foreign = {"Origin": "https://evil.example"}
    assert client.post("/search", data=FORM, headers=foreign).status_code == 403
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400
    assert not any(site.requests for site in sites.values())


def test_the_comparison_shows_both_operators_and_the_change(filled: TestClient) -> None:
    page = filled.get("/", params=FORM)
    text = plain(page.text)
    assert "500 000" in text and "700 000" in text and "−110 000" in text
    assert "6 янв, ср, 7 ночей" in text
    assert "<b>Bay" not in text
    assert "default-src 'none'" in page.headers["Content-Security-Policy"]


def cells(page: str) -> list[str]:
    """The text of each operator's cell."""
    found = re.findall(r'<td data-operator="(.+?)</td>', page, re.DOTALL)
    return [" ".join(re.sub(r"<[^>]*>", " ", cell.split(">", 1)[1]).split()) for cell in found]


def test_a_price_is_shown_with_its_flight_room_and_conditions(
    store: Store, client: TestClient
) -> None:
    rival = replace(STAY, price=700_000, room="Deluxe Non-Refundable", on_request=False)
    store.save("kompas", TRIP, [replace(STAY, room="Standard Room")], NOW, complete=True)
    store.save("selfie", TRIP, [rival], NOW, complete=True)
    store.save("funsun", TRIP, [replace(rival, room="?", departure="05:10")], NOW, complete=True)
    store.save("kazunion", TRIP, [replace(rival, room="?", departure="")], NOW, complete=True)
    selfie, funsun, kompas, kazunion = cells(plain(client.get("/", params=FORM).text))
    assert kompas == "500 000 чартер в 03:00 стандарт, по запросу"
    assert selfie == "700 000 тот же рейс делюкс, невозвратный"
    assert funsun == "700 000 чартер в 05:10"
    assert kazunion == "700 000 регулярный рейс"


def test_only_one_flight_of_several_operators_can_be_asked_for(
    store: Store, client: TestClient
) -> None:
    elsewhere = replace(STAY, hotel_id="2", hotel="Lagoon")
    store.save("kompas", TRIP, [STAY, elsewhere], NOW, complete=True)
    later = replace(elsewhere, departure="05:10")
    store.save("selfie", TRIP, [STAY, later], NOW, complete=True)
    page = client.get("/", params={**FORM, "same_flight": "on"}).text
    assert "отелей: 1" in page and "Lagoon" not in page
    assert "отелей: 2" in client.get("/", params={**FORM, "shared": "on"}).text


def test_only_confirmed_places_can_be_asked_for(filled: TestClient, store: Store) -> None:
    store.save("funsun", TRIP, [replace(STAY, price=900_000, on_request=False)], NOW, complete=True)
    page = plain(filled.get("/", params={**FORM, "confirmed": "on"}).text)
    assert cells(page) == ["900 000 чартер в 03:00"]


def test_the_strip_of_days_leads_to_the_cheapest_one(store: Store, client: TestClient) -> None:
    week = replace(TRIP, last_day=DAY + timedelta(days=2))
    form = {**FORM, "to": "2027-01-08"}
    later = replace(STAY, check_in=week.last_day, price=450_000)
    store.save("kompas", week, [STAY, later], NOW, complete=True)
    page = client.get("/", params=form).text
    days = page.split('<nav class="days">')[1].split("</nav>")[0]
    assert [" ".join(day.split()) for day in re.findall(r"<b>(.+?)</b>", days)] == [
        "500",
        "нет",
        "450",
    ]
    [cheapest] = re.findall(r'<a href="([^"]+)" class="best"', days)
    narrowed = plain(client.get(cheapest.replace("&amp;", "&")).text)
    assert "Показан вылет 8 янв, пт" in narrowed
    assert "450 000" in narrowed and "500 000" not in narrowed
    # The other days stay in the strip, with their prices.
    assert narrowed.split('<nav class="days">')[1].count("<a href") >= 2


def test_a_dear_operator_is_named_once_and_a_cheap_hotel_is_marked(
    store: Store, client: TestClient
) -> None:
    hotels = [
        replace(STAY, hotel_id=name, hotel=name, price=600_000 + 50_000 * number)
        for number, name in enumerate(("Coral", "Lagoon", "Palm", "Reef", "Dune"))
    ]
    dear = [replace(hotel, price=hotel.price + 165_000, departure="") for hotel in hotels]
    hotels[2] = replace(hotels[2], price=600_000)
    store.save("kompas", TRIP, hotels, NOW, complete=True)
    store.save("selfie", TRIP, dear, NOW, complete=True)
    page = plain(client.get("/", params=FORM).text)
    sentence = "у Selfie Travel дороже, чем у KOMPAS, примерно на 165 тыс., рейс другой."
    assert page.count(sentence) == 1
    [marked] = [cell for cell in cells(page) if "дешевле обычного" in cell]
    assert marked.startswith("600 000 дешевле обычного на 100 тыс.")
    assert page.count('class="price best good"') == 1


def test_the_sum_an_operator_adds_is_told_for_the_chosen_day(
    store: Store, client: TestClient
) -> None:
    week = replace(TRIP, last_day=DAY + timedelta(days=1))
    cheap = [
        replace(STAY, hotel_id=name, hotel=name, check_in=day)
        for name in ("Coral", "Lagoon", "Palm", "Reef", "Dune")
        for day in (week.first_day, week.last_day)
    ]
    dear = [
        replace(stay, price=stay.price + (165_000 if stay.check_in == DAY else 240_000))
        for stay in cheap
    ]
    store.save("kompas", week, cheap, NOW, complete=True)
    store.save("selfie", week, dear, NOW, complete=True)
    form = {**FORM, "to": week.last_day.isoformat()}
    assert "на 165–240 тыс." in plain(client.get("/", params=form).text)
    assert "на 165 тыс." in plain(client.get("/", params={**form, "day": str(DAY)}).text)


def test_a_price_below_the_cut_is_called_unread(store: Store, client: TestClient) -> None:
    store.save("selfie", TRIP, [STAY], NOW, complete=True)
    others = [replace(STAY, hotel_id="2", hotel="Lagoon", price=300_000)]
    store.save("kompas", TRIP, others, NOW, complete=True, cuts={DAY: 400_000})
    assert cells(plain(client.get("/", params=FORM).text)) == [
        "",
        "300 000 чартер в 03:00 по запросу",
        "500 000 чартер в 03:00 по запросу",
        "не прочитано дороже 400 тыс.",
    ]


def test_the_party_is_named_and_its_prices_stay_apart(
    filled: TestClient, store: Store, reader: Reader, sites: dict[str, Site]
) -> None:
    family = {**FORM, "adults": "2", "children": "7 3"}
    assert "Свежих цен на эти даты нет" in filled.get("/", params=family).text
    trip = replace(TRIP, party=Party(2, (3, 7)))
    store.save("kompas", trip, [replace(STAY, price=950_000)], NOW, complete=True)
    page = plain(filled.get("/", params=family).text)
    assert "Цены за двоих взрослых и детей 3 и 7 лет" in page and 'value="3, 7"' in page
    assert "950 000" in page and "500 000" not in page
    page = plain(filled.get("/", params=FORM).text)
    assert "Цены за двоих с перелётом" in page and "950 000" not in page
    filled.post("/search", data=family)
    wait(reader, trip)
    [asked] = sites["kompas"].searches
    assert (asked["ADULT"], asked["CHILD"], asked["AGES"]) == ("2", "2", "3,7")


def test_the_form_filters_and_keeps_its_values(filled: TestClient) -> None:
    cheap = plain(filled.get("/", params={**FORM, "meal": "", "max_price": "600 000"}).text)
    assert "500 000" in cheap and "700 000" in cheap and 'value="600 000"' in cheap
    assert "другие операторы рядом могут стоить дороже" in cheap
    assert "ничего не подошло" in filled.get("/", params={**FORM, "max_price": "400000"}).text
    page = filled.get("/", params={**FORM, "stars": "5"}).text
    assert "ничего не подошло" in page and 'value="2027-01-06"' in page
    page = filled.get("/", params={**FORM, "to": "2027-01-07", "from": "2027-01-07"}).text
    assert "Свежих цен на эти даты нет" in page


@pytest.mark.parametrize(
    ("form", "status", "message"),
    [
        ({"from": "tomorrow"}, 400, "«tomorrow» не дата"),
        ({"from": "9999-12-31", "to": ""}, 400, "Так далеко туры не продают"),
        ({"to": "2027-02-06"}, 400, "не больше 14"),
        ({"to": "2027-01-01"}, 400, "раньше первого"),
        ({"min_nights": "9"}, 400, "Ночей от 9 до 7: числа стоят наоборот"),
        ({"min_nights": "0"}, 400, "от 1 до 28"),
        ({"max_nights": "29"}, 400, "от 1 до 28"),
        ({"stars": "-1"}, 400, "нужно целое число"),
        ({"min_nights": "7 ночей"}, 400, "«7 ночей» не подходит"),
        ({"max_price": "9" * 30}, 400, "нужно целое число"),
        ({"meal": "XX"}, 400, "Питания «XX» нет"),
        ({"country": "XX"}, 404, "Такого направления нет"),
        ({"adults": "5"}, 400, "Взрослых может быть от 1 до 4"),
        ({"adults": "0"}, 400, "Взрослых может быть от 1 до 4"),
        ({"children": "18"}, 400, "возраст ребёнка"),
        ({"children": "1,2,3,4"}, 400, "детей может быть не больше 3"),
        ({"day": "tomorrow"}, 400, "«tomorrow» не дата"),
    ],
)
def test_a_bad_address_is_explained(
    filled: TestClient, form: dict[str, str], status: int, message: str
) -> None:
    page = filled.get("/", params={**FORM, **form})
    assert page.status_code == status
    assert message in page.text and "К поиску" in page.text


def test_a_past_day_is_refused(client: TestClient) -> None:
    past = {**FORM, "from": "2020-01-01", "to": "2020-01-02"}
    assert "уже прошла" in client.post("/search", data=past).text


def test_the_hotel_page_shows_the_history_and_links_to_the_operator(filled: TestClient) -> None:
    link = filled.get("/", params=FORM).text.split('href="/hotel/')[1].split('"')[0]
    page = plain(filled.get(f"/hotel/{link}".replace("&amp;", "&")).text)
    assert 'href="https://op/1"' in page
    assert "610 000, чартер в 03:00, Suite, BB" in page
    assert "500 000, чартер в 03:00, Attic, BB" in page
    assert "KOMPAS, чартер в 03:00: Coast (block Sky Air)" in page
    # Two equal steps: the high price first, then the low one.
    assert 'points="0.0,2.0 80.0,2.0 80.0,30.0 160.0,30.0"' in page
    assert "Attic, по запросу" in page
    assert 'href="/?origin=ALA' in page


def test_another_name_of_the_hotel_is_shown(store: Store, client: TestClient) -> None:
    renamed = replace(STAY, hotel="Moon (ex. Sun Bay)", price=700_000)
    store.save("kompas", TRIP, [replace(STAY, hotel="Sun Bay")], NOW, complete=True)
    store.save("selfie", TRIP, [renamed], NOW, complete=True)
    assert "Selfie Travel: Moon (ex. Sun Bay)" in client.get("/", params=FORM).text
    assert "Selfie Travel: Moon (ex. Sun Bay)" in client.get("/hotel/sun-bay", params=ROUTE).text


def test_unknown_pages(filled: TestClient) -> None:
    assert filled.get("/hotel/nowhere", params=ROUTE).status_code == 404
    assert "Такой страницы нет" in filled.get("/nowhere").text


@pytest.mark.parametrize(
    ("number", "text"), [(1, "1 ночь"), (3, "3 ночи"), (11, "11 ночей"), (22, "22 ночи")]
)
def test_russian_plurals(number: int, text: str) -> None:
    assert nights(number) == text


def hidden_fields(page: str) -> dict[str, str]:
    form = page.split('<form method="post" action="/watches"')[1].split("</form>")[0]
    return dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', form))


def test_a_search_can_be_watched_from_its_page(filled: TestClient, store: Store) -> None:
    page = plain(filled.get("/", params={**FORM, "max_price": "600000"}).text)
    assert "Сообщу, когда появится вариант до 600 000 или такой подешевеет." in page
    fields = hidden_fields(page)
    assert fields["max_price"] == "600000" and fields["from"] == "2027-01-06"
    answer = filled.post("/watches", data=fields, follow_redirects=False)
    assert (answer.status_code, answer.headers["location"]) == (303, "/watches")
    [watch] = store.watches()
    assert (watch.trip, watch.max_price, watch.hotel_key) == (TRIP, 600_000, None)
    page = plain(filled.get("/watches").text)
    assert "Алматы → ОАЭ, 6 янв, 7 ночей, на двоих" in page
    assert '<a href="https://op/1" rel="noreferrer" target="_blank"><b>500 000</b></a>' in page
    assert "у KOMPAS, Sun &lt;b&gt;Bay&lt;/b&gt;, 6 янв." in page
    again = plain(filled.get("/", params={**FORM, "max_price": "600000"}).text)
    assert "Вы уже следите за этим поиском" in again and "Следить за ценой" not in again
    filled.post("/watches", data=fields)
    assert len(store.watches()) == 1
    assert "Слежение за ценами: 1" in filled.get("/").text


def test_a_hotel_can_be_watched_and_the_watch_removed(filled: TestClient, store: Store) -> None:
    page = filled.get("/hotel/sun-b-bay-b", params=FORM).text
    assert "Сообщу, когда этот отель подешевеет на какой-нибудь из дней." in page
    filled.post("/watches", data=hidden_fields(page))
    [watch] = store.watches()
    assert (watch.hotel_key, watch.hotel) == ("sun-b-bay-b", "Sun <b>Bay</b>")
    page = filled.get("/watches").text
    assert "Sun &lt;b&gt;Bay&lt;/b&gt;: Алматы → ОАЭ" in page
    assert 'href="/hotel/sun-b-bay-b?origin=ALA&amp;country=AE&amp;from=2027-01-06' in page
    assert "Вы уже следите за этим отелем" in filled.get("/hotel/sun-b-bay-b", params=FORM).text
    filled.post(f"/watches/{watch.id}/remove")
    assert store.watches() == []
    assert "Пока вы ни за чем не следите" in filled.get("/watches").text


def test_a_watch_shows_its_news(
    client: TestClient, store: Store, reader: Reader, sites: dict[str, Site]
) -> None:
    trip = replace(TRIP, first_day=SITE_DAY, last_day=SITE_DAY)
    form = {**FORM, "from": SITE_DAY.isoformat(), "to": SITE_DAY.isoformat()}
    sites["kompas"].tours = [Tour(price=600_000)]
    client.post("/search", data=form)
    wait(reader, trip)
    client.post("/watches", data=hidden_fields(client.get("/", params=form).text))
    sites["kompas"].tours = [Tour(price=540_000)]
    # The page reads the watched search on its own once it is due.
    assert reader.read_watched(Schedule()) is None
    store.record_search(trip, NOW - timedelta(hours=5))
    assert reader.read_watched(Schedule()) == trip
    wait(reader, trip)
    page = plain(client.get("/watches").text)
    assert "Sun Bay Hotel 4*</a>, " in page
    assert "540 000 у KOMPAS, дешевле на 60 000 (10%)" in page
    assert "<b>540 000</b></a> у KOMPAS" in page
    assert "В начале слежения было от 600 000." in page
    assert "Новостей за сутки: 1" in client.get("/").text


def test_telegram_is_connected_on_the_page_and_the_token_is_not_shown(
    client: TestClient, store: Store, bot: Bot
) -> None:
    page = client.get("/watches").text
    assert "@BotFather" in page and "/newbot" in page
    refused = client.post("/telegram", data={"token": "987654321:AAH" + "y" * 30, "chat": ""})
    assert refused.status_code == 400 and "не узнал токен" in refused.text
    client.post("/telegram", data={"token": TOKEN, "chat": ""})
    assert bot.texts == [telegram.GREETING]
    page = client.get("/watches").text
    assert f"бот 123456789, чат {CHAT}" in page and TOKEN.split(":")[1] not in page
    client.post("/telegram/remove")
    assert telegram.stored(store) is None


def test_other_sites_cannot_change_the_watches(filled: TestClient, store: Store) -> None:
    foreign = {"Origin": "https://evil.example"}
    assert filled.post("/watches", data=FORM, headers=foreign).status_code == 403
    assert filled.post("/telegram", data={"token": TOKEN}, headers=foreign).status_code == 403
    assert filled.post("/watches/1/remove", headers=foreign).status_code == 403
    assert store.watches() == [] and telegram.stored(store) is None


def test_a_search_is_watched_only_when_every_operator_has_answered(
    filled: TestClient, reader: Reader
) -> None:
    reader._waiting.add(TRIP)
    page = filled.get("/", params=FORM).text
    assert "когда ответят все операторы" in page and "Следить за ценой" not in page


def test_past_days_cannot_be_watched(client: TestClient) -> None:
    past = {**FORM, "from": "2020-01-01", "to": "2020-01-02"}
    assert "Следить за ценой" not in client.get("/", params=past).text
    assert "уже прошли" in client.post("/watches", data=past).text
