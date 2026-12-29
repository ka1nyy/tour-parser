from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date

from tour_parser.hotel_names import same_words
from tour_parser.models import OPERATORS, Operator
from tour_parser.store import Offer


@dataclass(frozen=True, slots=True)
class Comparison:
    """One stay in one hotel, with the cheapest offer of each operator that sells it."""

    best: Offer
    offers: dict[str, Offer] = field(default_factory=dict)

    def flies_with_best(self, offer: Offer) -> bool:
        """The same day and minute from the same city to the same hotel: hardly two flights."""
        return (
            offer is not self.best
            and bool(offer.departure)
            and offer.departure == self.best.departure
        )


def stay(offer: Offer) -> tuple[object, ...]:
    """What has to be the same for two prices to be comparable."""
    meals = offer.meal or offer.meal_text
    return offer.hotel_key, offer.check_in, offer.nights, offer.hotel_nights, meals


def compare(
    offers: list[Offer],
    *,
    shared_only: bool = False,
    same_flight: bool = False,
    max_price: int | None = None,
) -> list[Comparison]:
    """Puts offers side by side only when hotel, dates, length and meals are the same.

    Expects the cheapest offers first and keeps that order. With same_flight a row holds one
    flight, sold by several operators. max_price is for the cheapest offer of a row.
    """
    if same_flight:
        offers = [offer for offer in offers if offer.departure]
    by_stay: dict[tuple[object, ...], Comparison] = {}
    for offer in offers:
        key = (stay(offer), same_flight and offer.departure)
        by_stay.setdefault(key, Comparison(offer)).offers.setdefault(offer.operator, offer)
    alone = not (shared_only or same_flight)
    rows = [row for row in by_stay.values() if len(row.offers) > 1 or alone]
    if max_price is not None:
        rows = [row for row in rows if row.best.price <= max_price]
    return rows


def cheapest_per_hotel(rows: list[Comparison]) -> list[Comparison]:
    hotels: dict[str, Comparison] = {}
    for row in rows:
        hotels.setdefault(row.best.hotel_key, row)
    return list(hotels.values())


def cheapest_per_day(rows: list[Comparison]) -> dict[date, int]:
    days: dict[date, int] = {}
    for row in rows:
        days.setdefault(row.best.check_in, row.best.price)
    return days


def sellers(rows: list[Comparison]) -> list[Operator]:
    """The operators that need a column."""
    return [operator for operator in OPERATORS if any(operator.slug in row.offers for row in rows)]


def programmes(offers: Iterable[Offer]) -> list[tuple[Operator, str | None, str]]:
    """The tours behind the offers: their names tell the airline and the airport."""
    found = {(offer.operator, offer.departure, offer.programme) for offer in offers}
    return [
        (operator, departure, programme)
        for operator in OPERATORS
        for slug, departure, programme in sorted(found, key=str)
        if slug == operator.slug and programme
    ]


def other_names(hotel: str, offers: Iterable[Offer]) -> dict[str, str]:
    """Other names of the hotel and who uses them: a wrong match shows itself here."""
    used = {(offer.hotel, offer.operator) for offer in offers if not same_words(offer.hotel, hotel)}
    return {
        name: ", ".join(operator.name for operator in OPERATORS if (name, operator.slug) in used)
        for name in sorted({name for name, _ in used})
    }
