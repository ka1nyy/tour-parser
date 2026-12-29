from dataclasses import dataclass
from datetime import date, timedelta

from tour_parser.party import COUPLE, Party

# With five pages of offers a day this still fits the time limit of a run.
MAX_DAYS = 14
MAX_NIGHTS = 28
FARTHEST_DEPARTURE = timedelta(days=730)

# From the poorest to the richest, so "at least HB" is a slice.
MEALS = ("RO", "BB", "HB", "FB", "AI", "UAI")
MEAL_NAMES = {
    "RO": "без питания",
    "BB": "завтрак",
    "HB": "завтрак и ужин",
    "FB": "трёхразовое",
    "AI": "всё включено",
    "UAI": "ультра всё включено",
}


@dataclass(frozen=True, slots=True)
class Operator:
    slug: str
    name: str
    search_url: str


OPERATORS = (
    Operator("selfie", "Selfie Travel", "https://b2b.selfietravel.kz/search_tour"),
    Operator("funsun", "FUN&SUN", "https://b2b.fstravel.asia/search_tour"),
    Operator("crystalbay", "Crystal Bay", "https://booking-kz.crystalbay.com/search_tour"),
    Operator("kompas", "KOMPAS", "https://online.kz.kompastour.com/search_tour"),
    Operator("kazunion", "Kazunion", "https://online.kazunion.com/search_tour"),
)


@dataclass(frozen=True, slots=True)
class Trip:
    """What the traveller asks for. Prices are for the whole party, flight included."""

    origin: str
    country: str
    first_day: date
    last_day: date
    min_nights: int
    max_nights: int
    party: Party = COUPLE

    @property
    def days(self) -> int:
        return (self.last_day - self.first_day).days + 1


@dataclass(frozen=True, slots=True)
class Stay:
    """The cheapest offer of one operator for a hotel, check-in day and length."""

    hotel_id: str
    hotel: str
    stars: int | None
    area: str
    check_in: date
    nights: int
    hotel_nights: int
    meal: str | None
    meal_text: str
    room: str
    on_request: bool
    # As printed, "05:10", for the seats an operator has bought on a charter or a block of a flight.
    # Empty for a ticket from an airline's booking system: its time is not known beforehand.
    departure: str
    programme: str
    price: int
    url: str

    @property
    def identity(self) -> tuple[object, ...]:
        # Not the meal plan: operators list one offer per hotel and day, and between two meal
        # plans at one price they pick a different one each time.
        return self.hotel_id, self.check_in, self.nights, self.hotel_nights
