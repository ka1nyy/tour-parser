from dataclasses import replace
from datetime import timedelta

import pytest
from test_compare import OFFER

from tour_parser.compare import compare
from tour_parser.market import Market
from tour_parser.models import OPERATORS
from tour_parser.store import Cut, Offer
from tour_parser.wording import surcharge

DAY = OFFER.check_in
HOTELS = (500_000, 620_000, 640_000, 700_000, 900_000)


def offers(operator: str, extra: int, **details: object) -> list[Offer]:
    """The same hotels at an operator that adds one sum to each of them."""
    return [
        replace(
            OFFER, operator=operator, hotel_key=f"hotel-{price}", price=price + extra, **details
        )
        for price in HOTELS
    ]


def cheapest_first(*lists: list[Offer]) -> list[Offer]:
    return sorted((offer for some in lists for offer in some), key=lambda offer: offer.price)


def sentences(*lists: list[Offer]) -> list[str]:
    found = Market(cheapest_first(*lists), []).surcharges({DAY, DAY + timedelta(days=1)})
    return [surcharge(extra).replace("\N{NO-BREAK SPACE}", " ") for extra in found]


def test_one_sum_for_all_hotels_is_told_once_and_no_hotel_stands_out() -> None:
    kompas, selfie = offers("kompas", 0), offers("selfie", 165_000, departure="")
    assert sentences(kompas, selfie) == [
        "Тот же отель у Selfie Travel дороже, чем у KOMPAS, примерно на 165 тыс., рейс другой."
    ]
    market = Market(cheapest_first(kompas, selfie), [])
    assert not any(market.saving(offer) for offer in kompas + selfie)


def test_a_hotel_stands_out_when_its_own_price_is_lower() -> None:
    kompas, selfie = offers("kompas", 0), offers("selfie", 165_000)
    kompas[2] = replace(kompas[2], price=560_000)
    market = Market(cheapest_first(kompas, selfie), [])
    assert [market.saving(offer) for offer in kompas] == [0, 0, 80_000, 0, 0]
    # Less than a twentieth of the price is not worth a word.
    kompas[2] = replace(kompas[2], price=610_000)
    assert market.saving(kompas[2]) == 0


def test_another_class_of_room_explains_a_low_price() -> None:
    kompas, selfie = offers("kompas", 0), offers("selfie", 165_000)
    kompas[2] = replace(kompas[2], price=560_000)
    selfie[2] = replace(selfie[2], room="Deluxe")
    assert Market(cheapest_first(kompas, selfie), []).saving(kompas[2]) == 0


@pytest.mark.parametrize(
    ("departures", "reason"),
    [
        (("03:00", "03:00"), "хотя рейс тот же"),
        (("03:00", "05:10"), "рейс другой"),
        (("", ""), "возможно, дело в рейсе"),
        ((None, "05:10"), "возможно, дело в рейсе"),
    ],
)
def test_the_flight_is_named_as_the_reason_only_when_it_is_known(
    departures: tuple[str | None, str | None], reason: str
) -> None:
    kompas, selfie = (
        offers(operator, extra, departure=departure)
        for operator, extra, departure in zip(
            ("kompas", "selfie"), (0, 100_000), departures, strict=True
        )
    )
    [sentence] = sentences(kompas, selfie)
    assert sentence.endswith(f"примерно на 100 тыс., {reason}.")


def test_days_with_different_sums_and_rivals_are_told_together() -> None:
    next_day = {"check_in": DAY + timedelta(days=1)}
    assert sentences(
        offers("kompas", 0),
        offers("selfie", 100_000),
        offers("funsun", 0, **next_day),
        offers("selfie", 240_000, **next_day),
    ) == [
        "Тот же отель у Selfie Travel дороже, чем у других, примерно на 100–240 тыс., "
        "хотя рейс тот же."
    ]


def test_an_operator_that_is_cheaper_on_one_day_is_not_called_dear() -> None:
    next_day = {"check_in": DAY + timedelta(days=1)}
    lists = [offers("kompas", 0), offers("selfie", 100_000)]
    turned = [offers("kompas", 100_000, **next_day), offers("selfie", 0, **next_day)]
    assert sentences(*lists, *turned) == []


def test_each_flight_of_an_operator_has_its_own_sum() -> None:
    kompas = offers("kompas", 0) + [
        replace(offer, hotel_key=f"{offer.hotel_key}-b") for offer in offers("kompas", 0)
    ]
    block = offers("funsun", 0, departure="05:10")
    scheduled = [
        replace(offer, hotel_key=f"{offer.hotel_key}-b")
        for offer in offers("funsun", 200_000, departure="")
    ]
    market = Market(cheapest_first(kompas, block, scheduled), [])
    assert not any(market.saving(offer) for offer in kompas)


def test_a_few_shared_hotels_teach_nothing() -> None:
    kompas, selfie = offers("kompas", 0)[:4], offers("selfie", 165_000)[:4]
    assert sentences(kompas, selfie) == []
    kompas[0] = replace(kompas[0], price=100_000)
    assert Market(cheapest_first(kompas, selfie), []).saving(kompas[0]) == 0


def test_a_cut_list_explains_an_empty_place() -> None:
    selfie, _, _, kompas, _ = OPERATORS
    alone = replace(OFFER, operator="funsun", price=700)
    breakfast = replace(OFFER, operator="kompas", hotel_key="moon", meal="HB")
    cuts = [Cut("kompas", DAY, 7, 7, 600), Cut("selfie", DAY + timedelta(days=1), 7, 7, 600)]
    market = Market([breakfast, alone], cuts)
    [_, row] = compare([breakfast, alone])
    assert market.read_up_to(row, kompas) == 600
    assert market.read_up_to(row, selfie) is None
    # Kompas has been read for this hotel: it sells other meals.
    [_, moon] = compare([breakfast, replace(alone, hotel_key="moon")])
    assert market.read_up_to(moon, kompas) is None
    longer = replace(row, best=replace(alone, nights=8))
    assert market.read_up_to(longer, kompas) is None


def test_a_hotel_that_belongs_above_the_cut_is_not_sold() -> None:
    funsun, kompas = offers("funsun", 0), offers("kompas", 40_000)
    cut = Cut("kompas", DAY, 7, 7, 700_000)
    cheap, dear = (
        replace(OFFER, operator="funsun", hotel_key="moon", price=price)
        for price in (600_000, 660_000)
    )
    for offer, answer in ((cheap, None), (dear, 700_000)):
        market = Market(cheapest_first(funsun, kompas, [offer]), [cut])
        [row] = compare([offer])
        assert market.read_up_to(row, OPERATORS[3]) == answer
