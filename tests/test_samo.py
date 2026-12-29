import asyncio
from dataclasses import replace
from datetime import timedelta

import httpx
import pytest
from samo_site import DAY, Site, Tour, results

from tour_parser.client import Blocked
from tour_parser.models import OPERATORS, Stay, Trip
from tour_parser.party import Party
from tour_parser.samo import LayoutChanged, NotOffered, Search, open_search

TRIP = Trip("ALA", "AE", DAY, DAY + timedelta(days=6), 7, 9)
SEARCH = Search(
    OPERATORS[0], TRIP, town="11", country="77", currency="5", grouping="40", oldest_child=11
)


def read_one(tour: Tour) -> Stay:
    [stay] = SEARCH.read(results([tour])).stays
    return stay


def open_on(site: Site) -> Search:
    async def get(url: str, params: dict[str, str] | None = None) -> str:
        return site.answer(httpx.Request("GET", url, params=params)).text

    return asyncio.run(open_search(OPERATORS[0], TRIP, get))


def test_reads_every_field_of_a_row() -> None:
    stay = read_one(
        Tour(
            hotel_id="42",
            cell='<a href="/hotel">Moon Hotel (ex. Sun)* 5*</a> (Bay (North))',
            nights=9,
            hotel_nights=8,
            room="Sea View / Deluxe / 2ADL",
            departure="Вс 01:00, 02:00",
            programme="Bay (block Sky Air)",
            price=1_090_546,
        )
    )
    link = httpx.URL(stay.url).params
    assert replace(stay, url="") == Stay(
        hotel_id="42",
        hotel="Moon Hotel (ex. Sun)",
        stars=5,
        area="Bay (North)",
        check_in=DAY,
        nights=9,
        hotel_nights=8,
        meal="BB",
        meal_text="BB",
        room="Sea View / Deluxe",
        on_request=False,
        departure="01:00, 02:00",
        programme="Bay (block Sky Air)",
        price=1_090_546,
        url="",
    )
    assert (link["HOTELS"], link["CHECKIN_BEG"], link["NIGHTS_TILL"]) == (
        "42",
        f"{DAY:%Y%m%d}",
        "9",
    )


@pytest.mark.parametrize(
    ("printed", "hotel", "stars"),
    [
        ("Palm Garden 4*", "Palm Garden", 4),
        ("Palm Garden 3*+", "Palm Garden", 3),
        ("Palm Garden 5* Deluxe", "Palm Garden", 5),
        ("Palm Garden NO*", "Palm Garden", None),
        ("Palm Garden S-class", "Palm Garden", None),
        ("Palm Garden 2", "Palm Garden 2", None),
        ("Palm Garden BOUTIQUE", "Palm Garden BOUTIQUE", None),
    ],
)
def test_the_category_is_told_from_the_name(printed: str, hotel: str, stars: int | None) -> None:
    stay = read_one(Tour(cell=f"{printed} (Old Town)"))
    assert (stay.hotel, stay.stars) == (hotel, stars)


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Room Only", "RO"),
        ("Breakfast", "BB"),
        ("HB Двухразовое питание", "HB"),
        ("Full Board", "FB"),
        ("Hard AI", "AI"),
        ("Soft All Inclusive", "AI"),
        ("Premium Ultra All Inclusive 24", "UAI"),
        ("All Inclusive Ultra", "UAI"),
        ("HAI", "AI"),
        ("E-class", "AI"),
        ("ABF", "BB"),
        ("AO", "RO"),
        ("Chef's table", None),
    ],
)
def test_meal_plans(text: str, code: str | None) -> None:
    stay = read_one(Tour(meal=text))
    assert (stay.meal, stay.meal_text) == (code, text)


def test_a_scheduled_flight_has_no_time() -> None:
    assert read_one(Tour(departure="")).departure == ""


def family_search(*ages: int) -> Search:
    return replace(SEARCH, trip=replace(TRIP, party=Party(2, ages)))


def test_a_child_too_old_for_the_form_is_asked_for_as_an_adult() -> None:
    query = family_search(3, 11, 12).query(DAY, 1)
    assert (query["ADULT"], query["CHILD"], query["AGES"]) == ("3", "2", "3,11")


@pytest.mark.parametrize(
    ("people", "accepted"),
    [
        ("adult-2 child-2", True),
        ("adult-3 child-1", True),  # This hotel counts the elder child as an adult.
        ("adult-2 child-1", False),
        ("adult-1 child-3", False),
        ("child-2", False),
    ],
)
def test_rows_for_a_family(people: str, accepted: bool) -> None:
    page = family_search(3, 11).read(results([Tour(people=people), Tour(people="adult-4 child-0")]))
    assert len(page.stays) == 1 + accepted


def test_sold_out_rows_are_not_offers() -> None:
    page = SEARCH.read(results([Tour(seats="YN"), Tour(flights="NY"), Tour(price=1)]))
    assert ([stay.price for stay in page.stays], page.skipped) == ([1], [])


@pytest.mark.parametrize("tour", [Tour(seats="YR"), Tour(flights="RY")])
def test_places_on_request_are_marked(tour: Tour) -> None:
    assert read_one(tour).on_request


@pytest.mark.parametrize(
    "stranger",
    [
        Tour(town="12"),
        Tour(state="78"),
        Tour(check_in=DAY - timedelta(days=1)),
        Tour(nights=10),
        Tour(people="adult-1 child-0"),
        Tour(people="adult-2 child-1"),
        Tour(programme=""),
        Tour(currency="USD"),
        Tour(price=0),
    ],
)
def test_rows_that_do_not_answer_the_search_are_skipped(stranger: Tour) -> None:
    page = SEARCH.read(results([Tour(), stranger]))
    assert (len(page.stays), len(page.skipped)) == (1, 1)


def test_no_offers_is_an_answer_but_an_unknown_page_is_not() -> None:
    assert SEARCH.read(results([])).stays == []
    with pytest.raises(LayoutChanged):
        SEARCH.read("<h1>Maintenance</h1>")
    with pytest.raises(LayoutChanged):
        SEARCH.read(results([Tour(cell="renamed column")]))


def test_a_captcha_stops_the_reading() -> None:
    with pytest.raises(Blocked):
        SEARCH.read('<form id="captchaForm"><input name="antibot"></form>')


def test_ids_come_from_the_form_of_the_operator() -> None:
    search = open_on(Site(countries={"Египет": "3", "ОАЭ": "901"}, oldest_child=14))
    assert search == Search(
        OPERATORS[0], TRIP, town="11", country="901", currency="5", grouping="40", oldest_child=14
    )
    with pytest.raises(NotOffered):
        open_on(Site(countries={"Египет": "3"}))
