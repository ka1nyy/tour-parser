# How it works

```mermaid
flowchart LR
    F[Search form] -->|ids of city, country, currency| Q[One query per day]
    Q --> P[Offers] --> D[(SQLite:<br/>stays and price history)]
    D --> C[Same hotel, day,<br/>nights and meals] --> M[Usual difference<br/>between operators] --> O[Search page / terminal]
    D --> W[Watches: lower than<br/>anything told before] --> N[Watch page / terminal / Telegram]
```

| File | |
|---|---|
| [`samo.py`](../src/tour_parser/samo.py) | Reads the form and the results of SAMO-Tour, the booking system of all five operators |
| [`client.py`](../src/tour_parser/client.py) | robots.txt, pauses, refusals, size and time limits |
| [`sync.py`](../src/tour_parser/sync.py) | One run: which queries are made, what counts as a complete answer |
| [`web.py`](../src/tour_parser/web.py), [`reader.py`](../src/tour_parser/reader.py) | The search page, and the reading that goes on behind it |
| [`store.py`](../src/tour_parser/store.py) | Prices, their history, holds on operators |
| [`hotel_names.py`](../src/tour_parser/hotel_names.py), [`hotels.py`](../src/tour_parser/hotels.py) | What a hotel name says, and which hotels are the same |
| [`compare.py`](../src/tour_parser/compare.py), [`rooms.py`](../src/tour_parser/rooms.py) | Which offers are the same, and how their rooms and refund rules differ |
| [`market.py`](../src/tour_parser/market.py) | What an operator usually adds, and which hotels are cheaper than that explains |
| [`watch.py`](../src/tour_parser/watch.py), [`telegram.py`](../src/tour_parser/telegram.py) | What is news for a watch, when a watched search is read, the message to Telegram |
| [`party.py`](../src/tour_parser/party.py), [`wording.py`](../src/tour_parser/wording.py) | Who travels; flights, dates and sums in Russian |

## Design decisions

- **No ids in the code.** The first version stored the numbers of tour programmes. They belong to a season: three months later two of the four operators read at that time answered "no data", and nothing looked broken. Now every id is read from the operator's own form, so one parser serves all five, and a new SAMO-Tour operator is one line in [`models.py`](../src/tour_parser/models.py).
- **One query per day.** Asked for a whole week, Selfie Travel returned 120 stays; asked day by day, 423. FUN&SUN cuts a list at 1000 rows without a word. So a week costs seven requests instead of one.
- **"No offers" and "I do not understand this page" are different results.** An empty table counts only together with the operator's own "no data" message. Otherwise the run fails and the stored prices stay.
- **An offer disappears only when it is proved missing.** The lists are sorted by price, so a list cut at 700,000 tells nothing about a dearer hotel: its old price stays until it is a day old, and without one the page says "not read above 700 thousand" instead of leaving the place empty. If a row could not be read, nothing disappears.
- **The history follows a stay, not a table row.** Operators list one offer per hotel and day. Between two meal plans at the same price they pick a different one each time, which looked like dozens of new and removed tours every ten minutes. A stay is now a hotel, a day and a length; the room and the meals are recorded with each price.
- **A wrong match can be seen.** The comparison is only as good as the matching of hotels, and no matching is perfect. So when an operator calls the hotel by another name, that name stands under the hotel.
- **SQLite and one process.** The first version ran PostgreSQL, Redis, Celery and nginx. A few thousand prices do not need them. A row in the database keeps two runs from reading one operator at the same time, and it expires if a run is killed.
- **The page has no scripts.** The button posts the form, a background thread reads the prices, and the results page reloads itself every three seconds until the last operator has answered. Prices less than an hour old are not read again; only the operators that did not answer are asked once more.
- **The page is closed to other sites.** It listens on this computer only, refuses any host name but its own, and does not start a search for a form sent from elsewhere.
- **selectolax instead of BeautifulSoup.** One result page can take 6 MB. Finding its rows took 25 ms instead of 800.

## A cheap hotel or a cheap flight

A hotel costs about the same at every operator. What differs is the flight and the margin, and that is nearly one sum for all hotels of a departure. On 10 January 2027 a hotel in the Emirates cost 340 thousand tenge more at Selfie Travel, on a scheduled flight, than at FUN&SUN on a charter. Shown at each of 150 hotels, this hides the few that are really cheap.

So for each pair of operators, day, length and flight the program takes the median difference over the hotels both sell, at least five of them. The page says it once, above the list. A hotel is marked only if its price is 5% lower than the prices of the others foretell.

To check this, each of 4168 offers was hidden and foretold from the other operators:

| | Median error | Three quarters are within |
|---|---|---|
| The price of the others | 16.2% | 28.9% |
| Plus the usual difference | 1.3% | 3.4% |

- **A sum, not a percentage.** With a percentage the median error is 3.6% instead of 1.7%, on 3606 offers.
- **Each flight is on its own.** An operator sells one day on a charter and on scheduled flights. With one difference for both, a quarter of the Emirates offers of 10 January were foretold more than 15% off; with one for each flight, 5%.
- **The flight is known by its time.** SAMO-Tour prints the time of departure only for charters and blocks of seats. The same day and time at two operators is called the same flight. Two scheduled flights are not: they may be any two flights of that day.
- **It also tells "not read" from "not sold".** If a hotel at its usual price would have come before the place where a list was cut, the operator does not sell it, and its place stays empty. Tried on 27 long lists cut to their first 100 rows: 1626 of the 4637 hotels that were not sold are recognised, and 56 of the 2116 further down the list are lost.
- **Another room is another price.** If both operators name the class of the room and the classes differ, the page shows them and the hotel is not marked.

## Children

Each price belongs to a party, "2+3,7" for two adults with children of three and seven, and is never shown for another. Two traps:

- **The operators' forms end at different ages**, from 11 years at Crystal Bay to 17 at KOMPAS. An older child sent as a child gets a price for any age. The limit is read from the form, and older children are asked for as adults.
- **Hotels have their own idea of a child.** For two adults and a child of twelve most rows say "three adults". A row is accepted if the number of people is right and no adult has become a child.

## Watching

A watch is a search, or one hotel of it, with the person's wishes and an optional price ceiling. After every read the watches are compared with the stored prices; nothing is asked from the operators for that.

- **The lowest price told, not the last price seen.** Each watch keeps, for each of its stays, the lowest price it has told about. A price is news only below that. Prices that go 500, 450, 520, 450 give one message, at 450. Comparing with the last price would have told 450 twice.
- **1% or more.** The operators give prices converted into tenge (SAMO-Tour puts them in `data-converted-price-number`), so the prices of a whole route can move a little with the rate of the day. A drop is news from 1%; smaller drops add up until they reach it, because the price told stays where it was.
- **A search follows hotels, a hotel follows days.** A search of a week has the same hotel on seven days, and its cheapest day changes often. So a search watch tells about the cheapest stay of each hotel, and a hotel watch about each day and length. Not about each meal plan: for the reason given above, a plan that changes at the same price would look like a new stay.
- **A new hotel dearer than all the others is not news.** On busy routes only the cheapest 100 offers of a day are read. When some of them sell out or get dearer, hotels from further down come into the list, new to the watch but not cheaper. So without a price limit a new stay is news only if it costs no more than the dearest one already told about. With a limit, anything under it is news.
- **It starts from what the person sees.** A new watch takes the prices on the page as told, so the first message is about something that has changed. A watch added in the terminal for a route that was never read has nothing to start from: its first run tells about every hotel (under the ceiling, if there is one), the cheapest ten in the message.
- **One message per check, and none twice.** News are taken for a message and marked in one transaction, so a second copy of the program, say cron while the page is open, cannot send them again. A message that did not go is sent with the next one as one line per stay, from the price told before it to the price now.
- **A hotel keeps its news when it is renamed.** A hotel's key changes when an operator with another name joins it. The prices told under the old key are found through the names behind it, so the hotel does not come back as new.
- **Telegram, not e-mail or a push service.** It needs no server and no account with this program: the person makes a bot, which is free, and the program finds the chat by reading the bot's last message. The token stays in the local database and does not appear in the page, in errors or in the log, where httpx would otherwise print it as part of the address. In the terminal, `tour-parser watch telegram` asks for the token instead of taking it as an argument, which would stay in the shell history.
- **The page reads on its own only while it is open.** A background service would need a different installer for each system. For the rest there is `tour-parser watch run` and cron.

What it cannot do: on busy routes only the cheapest 100 offers of a day are read, so a dear hotel can stay out of sight of its watch. The operator confirms the final price, as everywhere in this program.

## The same hotel under different names

The operators share no hotel ids, and their names differ: "Khaolak" and "Khao Lak", "Orchid Hotel Al Barsha" and "Golden Tulip Al Barsha", its former name. The names are compared word by word:

- **A rare word counts for more.** "Battuta" occurs in two hotels of the Emirates, "Dubai" in 170. The weights come from the names that have been read, so every country has its own.
- **Places are learnt.** Each operator has its own labels for resorts. Hotels with equal names show which labels mean the same place, and that helps to decide about the others.
- **Best pairs first.** An operator enters a hotel once, unless it lists it twice under the same name. So "Hyatt Regency Dubai" cannot take the place of "Hyatt Regency Dubai Creek Heights".
- **Some words count against.** If only one of the names says "adults only", "apartments" or a number, it is probably another hotel. Golden Sands 3 is not Golden Sands 5.

All hotels of a country are matched again after every answer, within a second. A hotel may get another key when an operator with another name joins it; old links still lead to it.

Measured on 1563 pairs from five countries, four operators, three days of January 2027:

| | Pairs found | Wrong pairs | Stays to compare |
|---|---|---|---|
| Equal names without "hotel", "resort" and the like | 997 (64%) | 0 | 1143 |
| The matching above | 1534 (98%) | 2 | 1576 |

The numbers in `hotels.py` were chosen on the same pairs. Chosen on four countries and tried on the fifth, they find 1538 pairs with 4 wrong ones. [`hotel_names.csv`](../tests/hotel_names.csv) keeps some 700 of these names as a test, with the pairs that are easiest to confuse.
