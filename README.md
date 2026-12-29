# Tour Parser

Compares package tours from Kazakhstan: the same hotel, day and meals at five operators, side by side.

[![CI](https://github.com/ka1nyy/tour-parser/actions/workflows/ci.yml/badge.svg)](https://github.com/ka1nyy/tour-parser/actions/workflows/ci.yml)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

[По-русски](README.ru.md)

![The search page: hotels with the prices of three operators side by side](docs/images/search.png)

*(Invented hotels and prices.)*

One tour costs very different money at different operators. On 27 December 2026 a search for Almaty to the UAE, departures 10–12 January, seven nights, found 265 stays that several operators sell: same hotel, same day, same meals. For half of them the gap was more than **22%, or 138 thousand tenge for two**. Most of it is the flight: FUN&SUN and Kazunion sold 114 of these stays on the same 05:10 charter, and for half of those the gap was under 4%, or 26 thousand.

Tour Parser asks Selfie Travel, FUN&SUN, Crystal Bay, KOMPAS and Kazunion, puts their prices side by side and remembers how they change. There is no account and no key.

## Download

**Windows.** Download [tour-parser-Windows.zip](https://github.com/ka1nyy/tour-parser/releases/latest/download/tour-parser-Windows.zip), unpack it and open `tour-parser.exe`. The program is not signed, so Windows asks once: "More info", then "Run anyway".

**macOS and Linux.** Paste this into the terminal:

```bash
mkdir -p ~/tour-parser && curl -L "https://github.com/ka1nyy/tour-parser/releases/latest/download/tour-parser-$(uname -s)-$(uname -m).tar.gz" | tar xz -C ~/tour-parser && ~/tour-parser/tour-parser
```

The search page opens in your browser. Next time start it with `~/tour-parser/tour-parser`. Its interface is in Russian, like the operators' sites. Choose a city, a country and the days of departure, and press «Найти туры». A week of departures takes from 20 seconds to a minute, and the page shows which operators have answered.

- The name of a hotel opens all its days and the price history.
- A price on the hotel page opens that tour on the operator's site.
- Search again tomorrow, and the page shows how each price has changed.

## Good to know

- Prices are for the people you choose, up to four adults and three children with their ages, flight included, in tenge. The operator confirms the final price and the places; tours that are only "on request" are marked.
- The flight is often what the price difference is. The time of a charter stands under each price, and a filter leaves only hotels that several operators sell on the same flight. For scheduled flights the operators give no time.
- Each operator shows its cheapest offer per hotel and day. If that is a room without meals at one and with breakfast at another, the two are not compared.
- On busy routes only the cheapest tours of each day are read. A hotel further down the list is shown as "not read" for that operator.
- Not every operator sells every route, and a site can be down. The page then says why, and searching again asks only those that did not answer.

The program names itself in the `User-Agent`, obeys `robots.txt`, makes one request at a time to each site with a two-second pause, and leaves a site alone for six hours after a refusal or a CAPTCHA. The prices belong to the operators: this is a personal tool, not a way to republish them.

## In the terminal

The same without a browser, for a script or cron:

```bash
tour-parser sync ALA AE                # read the prices
tour-parser search ALA AE --shared     # compare them
tour-parser sync NQZ TR --from 2027-06-01 --days 14 --nights 7-10
tour-parser sync ALA AE --adults 2 --children 3,7
tour-parser sync --help                # cities, countries and options
```

With `--pages 5`, `sync` reads up to 500 tours per day instead of the cheapest 100. FUN&SUN shows at most 1,000.

## How it works

All five operators use the same booking system. Tour Parser reads its public search form, asks for one day at a time, stores the prices in SQLite and matches hotels by name. When an operator calls a hotel differently, the page shows that name too, so a wrong match can be seen.

The decisions, and the traps in the operators' pages: [docs/how-it-works.md](docs/how-it-works.md).

## Development

You need [uv](https://docs.astral.sh/uv/).

```bash
uv run tour-parser
uv run pytest
uv run ruff check . && uv run mypy
tools/build.sh                         # the download for your system, into dist/
```

The tests run against an [invented operator site](tests/samo_site.py) with the same form, filters and paging as the real ones. They make no network calls. A new operator with the same booking system is one line in [`models.py`](src/tour_parser/models.py).

Nothing is found although the operator's site shows tours? Please open an issue with the route and the date.

## License

[MIT](LICENSE)
