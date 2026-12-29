"""Reads the public search page of SAMO-Tour, the booking system that all the operators run.

Every id in a query comes from the operator's own form. Tour programmes change with the season
and ids differ between operators, so a hard-coded id sooner or later finds nothing.
"""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlencode

from selectolax.lexbor import LexborHTMLParser, LexborNode

from tour_parser.client import Blocked, SourceError
from tour_parser.models import Operator, Stay, Trip
from tour_parser.places import CITIES, COUNTRIES

# FUN&SUN cuts a list at this many rows and does not say so.
_ROW_LIMIT = 1000

_MEALS = (
    ("UAI", r"\bUAI\b|\bultra\b|ультра"),
    # Savoy calls its all inclusive "E-class", Grand Oasis "G-class".
    ("AI", r"\b[HP]?AI\b|all inclusive|вс[её] включено|\b[EG][- ]class\b"),
    ("FB", r"\bFB\b|full board|полный пансион|тр[её]хразовое"),
    ("HB", r"\bHB\b|half board|полупансион|двухразовое"),
    ("BB", r"\b(BB|ABF)\b|breakfast|завтрак"),
    ("RO", r"\b(RO|AO)\b|room only|без питания"),
)

# "5*", "3*+", "5* Deluxe". "NO*" and "S-class", a Turkish category, give no number of stars.
_RATED = re.compile(
    r"(.+?)[\s.*']*\s(?:([1-5])\s*(?:\*\s*\+?|\+\s*\*)(?:\s*(?:deluxe|lux))?|NO\s*\*|S-class)",
    re.IGNORECASE,
)


class LayoutChanged(SourceError):
    """The page is not the search page this parser knows."""


class NotOffered(Exception):
    """The operator has no such city, country or currency in its form."""


@dataclass(frozen=True, slots=True)
class Page:
    stays: list[Stay]
    skipped: list[str]
    last_page: int
    cut: bool


@dataclass(frozen=True, slots=True)
class Search:
    """One route at one operator, with the ids its form uses."""

    operator: Operator
    trip: Trip
    town: str
    country: str
    currency: str
    grouping: str
    oldest_child: int

    def query(self, check_in: date, page: int) -> dict[str, str]:
        """One day per query: asked for a week, the operators leave offers out and do not say so."""
        return self._query(check_in, self.trip.min_nights, self.trip.max_nights) | {
            "HOTELS_ANY": "1",
            "PARTITION_PRICE": self.grouping,
            "PRICEPAGE": str(page),
        }

    def link(self, hotel_id: str, check_in: date, nights: int) -> str:
        """The operator's own page with every room of this hotel for these dates."""
        query = self._query(check_in, nights, nights) | {"HOTELS": hotel_id}
        return f"{self.operator.search_url}?{urlencode(query)}"

    def _query(self, check_in: date, min_nights: int, max_nights: int) -> dict[str, str]:
        # A child older than the form allows would be ignored, and any child's price returned.
        party = self.trip.party
        children = [age for age in party.ages if age <= self.oldest_child]
        return {
            "TOWNFROMINC": self.town,
            "STATEINC": self.country,
            "TOURINC": "0",
            "CHECKIN_BEG": f"{check_in:%Y%m%d}",
            "CHECKIN_END": f"{check_in:%Y%m%d}",
            "NIGHTS_FROM": str(min_nights),
            "NIGHTS_TILL": str(max_nights),
            "ADULT": str(party.size - len(children)),
            "CHILD": str(len(children)),
            "AGES": ",".join(map(str, children)),
            "CURRENCY": self.currency,
            "TOWNS_ANY": "1",
            "STARS_ANY": "1",
            "MEALS_ANY": "1",
            "ROOMS_ANY": "1",
            "FREIGHT": "1",
            "FILTER": "1",
            "DOLOAD": "1",
        }

    def read(self, html: str) -> Page:
        tree = _tree(html)
        rows = tree.css("tr.price_info")
        if not rows and "нет данных" not in _text(tree.css_first(".resultset")).casefold():
            raise LayoutChanged("на странице нет ни туров, ни слов «нет данных»")
        stays, skipped = [], []
        for row in rows:
            try:
                stay = self._stay(row)
            except ValueError as error:
                skipped.append(str(error))
            else:
                if stay is not None:
                    stays.append(stay)
        if rows and len(skipped) == len(rows):
            raise LayoutChanged(f"не читается ни одна строка: {skipped[0]}")
        links = [link.attributes["data-page"] or "" for link in tree.css(".pager [data-page]")]
        last_page = max((int(link) for link in links if link.isdecimal()), default=1)
        return Page(stays, skipped, last_page, cut=not links and len(rows) >= _ROW_LIMIT)

    def _stay(self, row: LexborNode) -> Stay | None:
        """The offer in a row, or None when it is sold out."""
        check_in = date.fromisoformat(_attribute(row, "data-checkin"))
        nights = int(_attribute(row, "data-nights"))
        asked = (
            _attribute(row, "data-townfrom") == self.town
            and _attribute(row, "data-state") == self.country
            and self.trip.first_day <= check_in <= self.trip.last_day
            and self.trip.min_nights <= nights <= self.trip.max_nights
            and self._is_for_party(row.attributes["class"] or "")
        )
        if not asked:
            raise ValueError("строка про другой поиск")

        flights = _statuses(row, r"fr_place_[rl] ([A-Z])\b")
        rooms = _statuses(row, r"hotel_availability_([A-Z])\b")
        if "N" in flights | rooms:
            return None

        price = row.css_first('.price[data-currency_title="KZT"]')
        amount = price and price.attributes.get("data-converted-price-number")
        if not amount or not re.fullmatch(r"[1-9]\d{0,11}(\.\d+)?", amount):
            raise ValueError("нет цены в тенге")
        cells = [cell for cell in row.iter() if cell.tag == "td"]
        if len(cells) < 8:
            raise ValueError("в таблице не хватает столбцов")
        hotel, stars, area = _hotel(_text(cells[4]))
        hotel_id = _attribute(row, "data-hotel")
        meal_text = _text(cells[6])
        return Stay(
            hotel_id=hotel_id,
            hotel=hotel,
            stars=stars,
            area=area,
            check_in=check_in,
            nights=nights,
            hotel_nights=int(_attribute(row, "data-hnights")),
            meal=_meal(meal_text),
            meal_text=meal_text,
            room=_text(cells[7]).rpartition("/")[0].strip() or _text(cells[7]),
            on_request="R" in flights | rooms,
            departure=", ".join(re.findall(r"\d\d:\d\d", _cell(row, "sortie"))),
            programme=_cell(row, "tour"),
            price=round(float(amount)),
            url=self.link(hotel_id, check_in, nights),
        )

    def _is_for_party(self, classes: str) -> bool:
        """Each hotel has its own age from which a child sleeps and pays as an adult."""
        adults, children = (re.search(rf"\b{who}-(\d+)", classes) for who in ("adult", "child"))
        if not adults or not children:
            return False
        party = self.trip.party
        return int(adults[1]) >= party.adults and int(adults[1]) + int(children[1]) == party.size


async def open_search(operator: Operator, trip: Trip, get: Callable[..., Awaitable[str]]) -> Search:
    """Finds the ids of a route: the list of countries depends on the chosen city."""
    form = _tree(await get(operator.search_url))
    town = _option(form, "TOWNFROMINC", CITIES[trip.origin])
    form = _tree(await get(operator.search_url, {"TOWNFROMINC": town}))
    grouping = form.css_first("input.PARTITION_PRICE")
    ages = [int(option.attributes["value"] or 0) for option in form.css("select.age_1 option")]
    if not ages:
        raise LayoutChanged("в форме нет возраста детей")
    return Search(
        operator,
        trip,
        town=town,
        country=_option(form, "STATEINC", COUNTRIES[trip.country]),
        currency=_option(form, "CURRENCY", "KZT"),
        grouping=(grouping and grouping.attributes.get("value")) or "0",
        oldest_child=max(ages),
    )


def _tree(html: str) -> LexborHTMLParser:
    tree = LexborHTMLParser(html)
    if tree.css_first("#captchaForm"):
        raise Blocked("сайт просит капчу")
    # Tooltips keep their text in scripts inside the cells.
    tree.strip_tags(["script", "style"])
    return tree


def _option(form: LexborHTMLParser, field: str, label: str) -> str:
    options = form.css(f"select.{field} option")
    if not options:
        raise LayoutChanged(f"в форме нет списка {field}")
    for option in options:
        if _text(option) == label and (value := option.attributes.get("value")):
            return value
    raise NotOffered(f"таких туров нет («{label}» нет в форме поиска)")


def _hotel(text: str) -> tuple[str, int | None, str]:
    """Splits "Sun Bay (ex. Moon) 4* (Beach (North))" into name, stars and area."""
    depth = 0
    for index in range(len(text) - 1, -1, -1):
        depth += {")": 1, "(": -1}.get(text[index], 0)
        if depth == 0:
            break
    name, area = text[:index].strip(), text[index + 1 : -1].strip()
    if not name or not area:
        raise ValueError("у отеля нет названия или места")
    rated = _RATED.fullmatch(name)
    if not rated:
        return name, None, area
    return rated[1], int(rated[2]) if rated[2] else None, area


def _meal(text: str) -> str | None:
    for code, pattern in _MEALS:
        if re.search(pattern, text, re.IGNORECASE):
            return code
    return None


def _statuses(row: LexborNode, pattern: str) -> set[str]:
    found = set(re.findall(pattern, row.html or ""))
    if not found:
        raise ValueError("не видно, есть ли места")
    return found


def _cell(row: LexborNode, name: str) -> str:
    text = _text(row.css_first(f"td.{name}"))
    if not text:
        raise ValueError(f"нет столбца {name}")
    return text


def _attribute(node: LexborNode, name: str) -> str:
    value = node.attributes.get(name)
    if not value:
        raise ValueError(f"нет {name}")
    return value


def _text(node: LexborNode | None) -> str:
    return " ".join(node.text(separator=" ").split()) if node else ""
