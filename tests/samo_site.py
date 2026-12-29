"""An invented SAMO site: the same form, filters and table as the real ones, made-up hotels."""

from dataclasses import dataclass, field, replace
from datetime import date, timedelta

import httpx

DAY = date.today() + timedelta(days=30)
CITIES = {"Алматы": "11", "Астана": "12"}


@dataclass(frozen=True)
class Tour:
    hotel_id: str = "1"
    cell: str = "Sun Bay Hotel 4* (Beach)"
    check_in: date = DAY
    nights: int = 7
    hotel_nights: int = 7
    meal: str = "BB <script>popup('BB')</script>"
    room: str = "Standard / 2AD"
    departure: str = "03:00"
    programme: str = "Coast from the capital (block)"
    price: int = 500_000
    flights: str = "YF"
    seats: str = "YY"
    state: str = "77"
    town: str = "11"
    people: str = "adult-2 child-0"
    currency: str = "KZT"

    def html(self) -> str:
        there, back = self.flights
        seats = "".join(f'<span class="hotel_availability_{mark}"></span>' for mark in self.seats)
        return f"""<tr class="even price_info {self.people}" data-townfrom="{self.town}"
            data-state="{self.state}" data-checkin="{self.check_in:%Y%m%d}"
            data-nights="{self.nights}" data-hnights="{self.hotel_nights}"
            data-hotel="{self.hotel_id}">
          <td></td><td class="sortie">{self.check_in:%d.%m.%Y} {self.departure}</td>
          <td class="tour">{self.programme}</td><td>{self.nights}</td>
          <td>{self.cell}</td><td>{seats}</td><td>{self.meal}</td><td>{self.room}</td>
          <td><span class="price" data-currency_title="{self.currency}"
               data-converted-price-number="{self.price}"></span></td>
          <td class="transport"><span class="fr_place_r {there}"></span>
              <span class="fr_place_l {back}"></span></td></tr>"""


def options(field: str, values: dict[str, str]) -> str:
    items = "".join(f'<option value="{value}">{name}</option>' for name, value in values.items())
    return f'<select class="{field}">{items}</select>'


def results(tours: list[Tour], pages: int = 1) -> str:
    links = "".join(f'<a data-page="{number}"></a>' for number in range(1, pages + 1))
    pager = f'<div class="pager">{links}</div>' if pages > 1 else ""
    table = "".join(tour.html() for tour in tours) or "Нет данных. Уточните параметры поиска."
    return f'<div class="resultset"><table>{table}</table>{pager}</div>'


@dataclass
class Site:
    tours: list[Tour] = field(default_factory=list)
    countries: dict[str, str] = field(default_factory=lambda: {"ОАЭ": "77"})
    page_size: int = 100
    row_limit: int | None = None
    oldest_child: int = 15
    robots: tuple[int, str] = (404, "")
    status: int = 200
    requests: list[httpx.URL] = field(default_factory=list)

    @property
    def searches(self) -> list[httpx.QueryParams]:
        return [url.params for url in self.requests if "DOLOAD" in url.params]

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request.url)
        if request.url.path == "/robots.txt":
            return httpx.Response(self.robots[0], text=self.robots[1])
        if self.status != 200:
            return httpx.Response(self.status)
        asked = request.url.params
        if "DOLOAD" in asked:
            return httpx.Response(200, text=self._search(asked))
        page = options("TOWNFROMINC", CITIES)
        if "TOWNFROMINC" in asked:
            page += options("STATEINC", self.countries) + options("CURRENCY", {"KZT": "5"})
            page += '<input class="PARTITION_PRICE" value="40">'
            ages = map(str, range(self.oldest_child + 1))
            page += options("age age_1", {age: age for age in ages})
        return httpx.Response(200, text=page)

    def _search(self, asked: httpx.QueryParams) -> str:
        if asked["TOURINC"] != "0":  # Last season's programme.
            return results([])
        people = f"adult-{asked['ADULT']} child-{asked['CHILD']}"
        found = [
            replace(tour, town=asked["TOWNFROMINC"], state=asked["STATEINC"], people=people)
            for tour in sorted(self.tours, key=lambda tour: (tour.check_in, tour.price))
            if asked["CHECKIN_BEG"] <= f"{tour.check_in:%Y%m%d}" <= asked["CHECKIN_END"]
            and int(asked["NIGHTS_FROM"]) <= tour.nights <= int(asked["NIGHTS_TILL"])
        ]
        if self.row_limit:
            return results(found[: self.row_limit])
        first = (int(asked["PRICEPAGE"]) - 1) * self.page_size
        pages = -(-len(found) // self.page_size)
        return results(found[first : first + self.page_size], pages)
