from dataclasses import replace
from datetime import UTC, date, datetime

from tour_parser.compare import (
    cheapest_per_day,
    cheapest_per_hotel,
    compare,
    other_names,
    programmes,
)
from tour_parser.store import Offer

OFFER = Offer(
    id=1,
    operator="kompas",
    hotel_key="bay-sun",
    hotel="Sun Bay",
    stars=4,
    area="Beach",
    check_in=date(2027, 1, 6),
    nights=7,
    hotel_nights=7,
    meal="BB",
    meal_text="BB",
    room="Standard",
    on_request=False,
    departure="03:00",
    programme="Coast (block)",
    price=500,
    previous_price=None,
    url="https://x",
    last_seen=datetime(2026, 12, 23, tzinfo=UTC),
)
RIVAL = replace(OFFER, operator="selfie", price=600, meal_text="Breakfast")


def test_offers_meet_only_when_the_stay_is_the_same() -> None:
    [row] = compare([OFFER, RIVAL])
    assert (row.best, row.offers) == (OFFER, {"kompas": OFFER, "selfie": RIVAL})
    for difference in (
        {"hotel_key": "moon"},
        {"check_in": date(2027, 1, 7)},
        {"nights": 8},
        {"hotel_nights": 6},
        {"meal": "HB"},
    ):
        assert len(compare([OFFER, replace(RIVAL, **difference)])) == 2


def test_unknown_meals_meet_only_under_the_same_name() -> None:
    table, buffet = (replace(OFFER, meal=None, meal_text=text) for text in ("Table", "Buffet"))
    assert len(compare([table, replace(buffet, operator="selfie")])) == 2


def test_an_operator_is_shown_with_its_cheapest_offer() -> None:
    [row] = compare([OFFER, replace(OFFER, id=2, price=700)])
    assert row.offers == {"kompas": OFFER}


def test_one_flight_of_several_operators() -> None:
    later, scheduled = (replace(RIVAL, departure=time) for time in ("05:10", ""))
    [row] = compare([OFFER, RIVAL])
    assert row.flies_with_best(RIVAL) and not row.flies_with_best(OFFER)
    assert compare([OFFER, RIVAL], same_flight=True) == [row]
    for other in (later, scheduled):
        assert not compare([OFFER, other])[0].flies_with_best(other)
        assert compare([OFFER, other], same_flight=True) == []
    # Two scheduled flights may be any two flights of the day.
    assert compare([replace(OFFER, departure=""), scheduled], same_flight=True) == []
    # The cheapest offer of all does not hide a pair on another flight.
    cheapest = replace(OFFER, operator="funsun", price=100, departure="09:00")
    assert compare([cheapest, OFFER, RIVAL], same_flight=True) == [row]


def test_a_price_limit_keeps_the_dearer_offers_of_an_affordable_stay() -> None:
    [row] = compare([OFFER, RIVAL], max_price=550)
    assert row.offers == {"kompas": OFFER, "selfie": RIVAL}
    assert compare([OFFER, RIVAL], max_price=450) == []


def test_the_lowest_price_of_each_day() -> None:
    later = replace(OFFER, check_in=date(2027, 1, 8), price=550)
    assert cheapest_per_day(compare([OFFER, later, RIVAL])) == {
        OFFER.check_in: 500,
        later.check_in: 550,
    }


def test_programmes_are_listed_once() -> None:
    [first, second] = programmes([OFFER, RIVAL, replace(OFFER, id=2)])
    assert (first[0].slug, second[0].slug) == ("selfie", "kompas")
    assert second[1:] == ("03:00", "Coast (block)")
    assert programmes([replace(OFFER, programme="")]) == []


def test_a_different_name_of_the_hotel_is_told() -> None:
    moon = replace(OFFER, operator="funsun", hotel="Moon (ex. Sun Bay)")
    offers = [OFFER, moon, replace(moon, operator="selfie"), replace(RIVAL, hotel="SUN BAY")]
    assert other_names("Sun Bay", offers) == {"Moon (ex. Sun Bay)": "Selfie Travel, FUN&SUN"}


def test_shared_only_and_one_row_per_hotel() -> None:
    later = {"check_in": date(2027, 1, 8)}
    alone = replace(OFFER, price=100, **later)
    rows = compare([alone, OFFER, RIVAL])
    assert [row.best for row in cheapest_per_hotel(rows)] == [alone]
    assert [row.best for row in compare([alone, OFFER, RIVAL], shared_only=True)] == [OFFER]
