"""Tells a cheap hotel from a cheap operator.

A hotel costs about the same at every operator. The rest of a tour, the flight and the margin, is
nearly one sum for all hotels of a departure. That sum is learnt from the hotels two operators
share, and a price stands out only when it differs by more.
"""

from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date
from itertools import permutations
from statistics import median
from typing import NamedTuple

from tour_parser.compare import Comparison, compare, stay
from tour_parser.models import OPERATORS, Operator
from tour_parser.rooms import room_class
from tour_parser.store import Cut, Offer

# Fewer shared hotels may agree by accident.
MIN_SHARED = 5
# A smaller part of the price is not worth a word.
NOTABLE = 0.05


class _Seller(NamedTuple):
    """An operator on one of its flights: each flight has its own cost."""

    check_in: date
    nights: int
    operator: str
    departure: str | None


class _Difference(NamedTuple):
    usual: float
    # Nine hotels of ten are dearer by at least this part of the price.
    least_share: float


@dataclass(frozen=True, slots=True)
class Surcharge:
    """What an operator adds to every hotel on the days shown, against its cheapest rival."""

    operator: Operator
    low: float
    high: float
    rival: Operator | None  # None when the days have different ones.
    same_flight: bool | None  # None when it is not known for all the days.


class Market:
    """Everything the operators offer on a route, to judge one hotel's prices against."""

    def __init__(self, offers: list[Offer], cuts: list[Cut]) -> None:
        self._cuts = cuts
        self._listed = {(offer.operator, offer.hotel_key, offer.check_in) for offer in offers}
        prices: dict[_Seller, dict[_Seller, list[tuple[int, int]]]] = defaultdict(
            lambda: defaultdict(list)
        )
        rows = compare(offers)
        self._stays = {stay(row.best): row.offers.values() for row in rows}
        for row in rows:
            for one, other in permutations(row.offers.values(), 2):
                prices[_seller(one)][_seller(other)].append((one.price, other.price))
        self._differences = {
            seller: {
                rival: _difference(shared)
                for rival, shared in rivals.items()
                if len(shared) >= MIN_SHARED
            }
            for seller, rivals in prices.items()
        }

    def saving(self, offer: Offer) -> int:
        """How much less this costs than the prices of the others foretell, if that is notable."""
        usual = self._differences.get(_seller(offer), {})
        foretold = [
            other.price + usual[_seller(other)].usual
            for other in self._stays.get(stay(offer), ())
            if _seller(other) in usual and _may_be_one_room(offer, other)
        ]
        if not foretold or offer.price > (1 - NOTABLE) * median(foretold):
            return 0
        return round(median(foretold)) - offer.price

    def surcharges(self, days: Collection[date]) -> list[Surcharge]:
        """The operators that are dearer on every one of these days, whatever the flight."""
        cheapest: dict[str, list[tuple[_Seller, _Seller, _Difference]]] = defaultdict(list)
        for seller, rivals in self._differences.items():
            if seller.check_in in days and rivals:
                rival = max(rivals, key=lambda rival: rivals[rival].usual)
                cheapest[seller.operator].append((seller, rival, rivals[rival]))
        return [
            _surcharge(operator, cheapest[operator.slug])
            for operator in OPERATORS
            if operator.slug in cheapest
            and all(extra.least_share >= NOTABLE for _, _, extra in cheapest[operator.slug])
        ]

    def read_up_to(self, row: Comparison, operator: Operator) -> int | None:
        """Where the operator's list was cut, if it may have this hotel further down."""
        best = row.best
        if (operator.slug, best.hotel_key, best.check_in) in self._listed:
            return None
        cut_at = max(
            (
                cut.price
                for cut in self._cuts
                if (cut.operator, cut.check_in) == (operator.slug, best.check_in)
                and cut.min_nights <= best.nights <= cut.max_nights
            ),
            default=None,
        )
        foretold = [
            offer.price - difference.usual
            for offer in row.offers.values()
            for rival, difference in self._differences.get(_seller(offer), {}).items()
            if rival.operator == operator.slug
        ]
        # At its usual price the hotel would have come before the cut: it is not sold there.
        if cut_at and foretold and median(foretold) < (1 - NOTABLE) * cut_at:
            return None
        return cut_at


def _seller(offer: Offer) -> _Seller:
    return _Seller(offer.check_in, offer.nights, offer.operator, offer.departure)


def _difference(shared: list[tuple[int, int]]) -> _Difference:
    shares = sorted(price / rival - 1 for price, rival in shared)
    return _Difference(median(price - rival for price, rival in shared), shares[len(shares) // 10])


def _may_be_one_room(offer: Offer, other: Offer) -> bool:
    classes = {room_class(offer.room), room_class(other.room)}
    return None in classes or len(classes) == 1


def _surcharge(
    operator: Operator, cheapest: list[tuple[_Seller, _Seller, _Difference]]
) -> Surcharge:
    rivals = {rival.operator for _, rival, _ in cheapest}
    same_flight = {_same_flight(seller, rival) for seller, rival, _ in cheapest}
    return Surcharge(
        operator,
        low=min(extra.usual for _, _, extra in cheapest),
        high=max(extra.usual for _, _, extra in cheapest),
        rival=next(op for op in OPERATORS if op.slug in rivals) if len(rivals) == 1 else None,
        same_flight=same_flight.pop() if len(same_flight) == 1 else None,
    )


def _same_flight(seller: _Seller, rival: _Seller) -> bool | None:
    times = {seller.departure, rival.departure}
    # Two scheduled flights have no time to compare.
    return None if None in times or times == {""} else len(times) == 1
