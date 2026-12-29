"""Dates, sums and flights the way people write them in Russian, whatever the system language is."""

from datetime import date, datetime

from tour_parser.compare import Comparison
from tour_parser.market import Surcharge
from tour_parser.models import MEAL_NAMES, OPERATORS
from tour_parser.places import CITIES, COUNTRIES
from tour_parser.rooms import non_refundable, room_class
from tour_parser.store import News, Offer, Watch

_MONTHS = ("янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")
_WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")


def short_day(day: date) -> str:
    return f"{day.day} {_MONTHS[day.month - 1]}"


def weekday(day: date) -> str:
    return _WEEKDAYS[day.weekday()]


def long_day(day: date) -> str:
    return f"{short_day(day)}, {weekday(day)}"


def local_time(moment: datetime) -> str:
    local = moment.astimezone()
    return f"{short_day(local)} {local:%H:%M}"


def nights(number: int) -> str:
    if number % 10 == 1 and number % 100 != 11:
        return f"{number} ночь"
    if number % 10 in (2, 3, 4) and number % 100 not in (12, 13, 14):
        return f"{number} ночи"
    return f"{number} ночей"


def nights_between(shortest: int, longest: int) -> str:
    return nights(shortest) if shortest == longest else f"{shortest}–{nights(longest)}"


def money(amount: int) -> str:
    return f"{amount:,}".replace(",", "\N{NO-BREAK SPACE}")


def thousands(amount: int) -> str:
    return f"{money(round(amount / 1000))}\N{NO-BREAK SPACE}тыс."


def flight(departure: str | None) -> str:
    if departure is None:
        return ""
    return f"чартер в {departure.replace(', ', ' или ')}" if departure else "регулярный рейс"


def flight_beside(row: Comparison, offer: Offer) -> str:
    return "тот же рейс" if row.flies_with_best(offer) else flight(offer.departure)


def room_beside(row: Comparison, offer: Offer) -> str:
    """The class of the room, named only when the operators sell different ones."""
    known = {room_class(other.room) for other in row.offers.values()} - {None}
    return (len(known) > 1 and room_class(offer.room)) or ""


def conditions(offer: Offer) -> str:
    refused = non_refundable(f"{offer.room} {offer.programme}")
    return ", ".join(["невозвратный"] * refused + ["по запросу"] * offer.on_request)


def surcharge(extra: Surcharge) -> str:
    low, high = (5 * round(amount / 5000) for amount in (extra.low, extra.high))
    amount = money(high) if low == high else f"{money(low)}–{money(high)}"
    rival = extra.rival.name if extra.rival else "других"
    reason = {
        True: "хотя рейс тот же",
        False: "рейс другой",
        None: "возможно, дело в рейсе",
    }[extra.same_flight]
    return (
        f"Тот же отель у {extra.operator.name} дороже, чем у {rival}, "
        f"примерно на {amount}\N{NO-BREAK SPACE}тыс., {reason}."
    )


def watch_title(watch: Watch) -> str:
    trip = watch.trip
    days = short_day(trip.first_day)
    if trip.last_day != trip.first_day:
        days += f" – {short_day(trip.last_day)}"
    title = (
        f"{CITIES[trip.origin]} → {COUNTRIES[trip.country]}, {days}, "
        f"{nights_between(trip.min_nights, trip.max_nights)}, на {trip.party}"
    )
    return f"{watch.hotel}: {title}" if watch.hotel else title


def watch_wishes(watch: Watch) -> str:
    wishes = []
    if watch.min_stars:
        wishes.append(f"от {watch.min_stars}*" if watch.min_stars < 5 else "5*")
    if watch.min_meal:
        wishes.append(f"{MEAL_NAMES[watch.min_meal]} или лучше")
    if watch.confirmed:
        wishes.append("места подтверждены")
    return ", ".join(wishes)


def promise(*, hotel: bool, max_price: int | None) -> str:
    """What a watch tells about."""
    if hotel and max_price:
        return f"Сообщу, когда этот отель будет стоить до {money(max_price)} за всех."
    if hotel:
        return "Сообщу, когда этот отель подешевеет на какой-нибудь из дней."
    if max_price:
        return f"Сообщу, когда появится вариант до {money(max_price)} или такой подешевеет."
    return "Сообщу, когда отель из этого поиска подешевеет или появится новый."


def news_hotel(news: News) -> str:
    return f"{news.hotel} {news.stars}*" if news.stars else news.hotel


def news_rest(news: News) -> str:
    """Everything a piece of news says after the name of the hotel."""
    operator = next((op.name for op in OPERATORS if op.slug == news.operator), news.operator)
    change = "новый вариант"
    if news.told:
        drop = news.told - news.price
        change = f"дешевле на {money(drop)} ({round(100 * drop / news.told)}%)"
    return (
        f", {short_day(news.check_in)}, {nights(news.nights)}, {news.meal}: "
        f"{money(news.price)} у {operator}, {change}"
    )
