import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import MappingProxyType

from tour_parser.hotels import Hotel, hotel_key, match_hotels
from tour_parser.models import MEAL_NAMES, MEALS, Stay, Trip
from tour_parser.party import COUPLE, Party

# A price nobody has confirmed for a day is history, not an offer.
FRESH_FOR = timedelta(hours=24)

_VERSION = 2
_SCHEMA = """
CREATE TABLE IF NOT EXISTS stays (
    id INTEGER PRIMARY KEY,
    operator TEXT NOT NULL,
    origin TEXT NOT NULL,
    country TEXT NOT NULL,
    hotel_id TEXT NOT NULL,
    hotel_key TEXT NOT NULL,
    hotel TEXT NOT NULL,
    stars INTEGER,
    area TEXT NOT NULL,
    check_in TEXT NOT NULL,
    nights INTEGER NOT NULL,
    hotel_nights INTEGER NOT NULL,
    meal TEXT,
    meal_text TEXT NOT NULL,
    room TEXT NOT NULL,
    on_request INTEGER NOT NULL,
    price INTEGER NOT NULL,
    url TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    gone INTEGER NOT NULL DEFAULT 0,
    party TEXT NOT NULL,
    departure TEXT,
    programme TEXT NOT NULL,
    UNIQUE (operator, origin, country, party, hotel_id, check_in, nights, hotel_nights)
);
CREATE INDEX IF NOT EXISTS stays_by_route ON stays (origin, country, party, check_in);
CREATE INDEX IF NOT EXISTS stays_by_hotel ON stays (country, operator, hotel_id);
CREATE TABLE IF NOT EXISTS prices (
    id INTEGER PRIMARY KEY,
    stay_id INTEGER NOT NULL REFERENCES stays (id),
    seen_at TEXT NOT NULL,
    price INTEGER NOT NULL,
    meal_text TEXT NOT NULL,
    room TEXT NOT NULL,
    departure TEXT
);
CREATE INDEX IF NOT EXISTS prices_by_stay ON prices (stay_id);
CREATE TABLE IF NOT EXISTS searches (
    origin TEXT NOT NULL,
    country TEXT NOT NULL,
    first_day TEXT NOT NULL,
    last_day TEXT NOT NULL,
    min_nights INTEGER NOT NULL,
    max_nights INTEGER NOT NULL,
    finished_at TEXT NOT NULL,
    party TEXT NOT NULL,
    PRIMARY KEY (origin, country, first_day, last_day, min_nights, max_nights, party)
);
CREATE TABLE IF NOT EXISTS cuts (
    operator TEXT NOT NULL,
    origin TEXT NOT NULL,
    country TEXT NOT NULL,
    party TEXT NOT NULL,
    check_in TEXT NOT NULL,
    min_nights INTEGER NOT NULL,
    max_nights INTEGER NOT NULL,
    price INTEGER NOT NULL,
    seen_at TEXT NOT NULL,
    PRIMARY KEY (operator, origin, country, party, check_in, min_nights, max_nights)
);
CREATE TABLE IF NOT EXISTS holds (
    operator TEXT PRIMARY KEY,
    until TEXT NOT NULL,
    reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS watches (
    id INTEGER PRIMARY KEY,
    origin TEXT NOT NULL,
    country TEXT NOT NULL,
    first_day TEXT NOT NULL,
    last_day TEXT NOT NULL,
    min_nights INTEGER NOT NULL,
    max_nights INTEGER NOT NULL,
    party TEXT NOT NULL,
    hotel_key TEXT,
    hotel TEXT,
    min_stars INTEGER,
    min_meal TEXT,
    confirmed INTEGER NOT NULL,
    max_price INTEGER,
    created_at TEXT NOT NULL,
    first_price INTEGER
);
CREATE TABLE IF NOT EXISTS told (
    watch_id INTEGER NOT NULL,
    item TEXT NOT NULL,
    price INTEGER NOT NULL,
    PRIMARY KEY (watch_id, item)
);
CREATE TABLE IF NOT EXISTS news (
    id INTEGER PRIMARY KEY,
    watch_id INTEGER NOT NULL,
    item TEXT NOT NULL,
    found_at TEXT NOT NULL,
    operator TEXT NOT NULL,
    hotel TEXT NOT NULL,
    stars INTEGER,
    check_in TEXT NOT NULL,
    nights INTEGER NOT NULL,
    meal TEXT NOT NULL,
    price INTEGER NOT NULL,
    told INTEGER,
    url TEXT NOT NULL,
    sent INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS news_by_watch ON news (watch_id, id);
CREATE TABLE IF NOT EXISTS settings (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
)
"""

# Version 0 has prices for couples only and no flights. SQLite cannot change a UNIQUE rule in place,
# so the tables are made again. The stays keep their ids, and with them the price history.
_UPGRADE = f"""
CREATE TEMP TABLE old_stays AS SELECT * FROM stays;
CREATE TEMP TABLE old_searches AS SELECT * FROM searches;
DROP TABLE stays;
DROP TABLE searches;
ALTER TABLE prices ADD COLUMN departure TEXT;
{_SCHEMA};
INSERT INTO stays SELECT *, '2', NULL, '' FROM old_stays;
INSERT INTO searches SELECT *, '2' FROM old_searches;
DROP TABLE old_stays;
DROP TABLE old_searches
"""

_UPSERT = """
INSERT INTO stays (operator, origin, country, party, hotel_id, hotel_key, hotel, stars, area,
                   check_in, nights, hotel_nights, meal, meal_text, room, on_request, departure,
                   programme, price, url, last_seen)
VALUES (:operator, :origin, :country, :party, :hotel_id, :hotel_key, :hotel, :stars, :area,
        :check_in, :nights, :hotel_nights, :meal, :meal_text, :room, :on_request, :departure,
        :programme, :price, :url, :last_seen)
ON CONFLICT DO UPDATE SET
    hotel = excluded.hotel, stars = excluded.stars, area = excluded.area, meal = excluded.meal,
    meal_text = excluded.meal_text, room = excluded.room, on_request = excluded.on_request,
    departure = excluded.departure, programme = excluded.programme, price = excluded.price,
    url = excluded.url, last_seen = excluded.last_seen, gone = 0
RETURNING id
"""

# A list goes from the cheapest to the dearest. So a stay it does not name is gone, unless the list
# was cut below its price. The same goes for a hotel listed with another length of stay: of several
# lengths asked for, operators show the cheapest.
_MARK_GONE = """
UPDATE stays SET gone = 1
WHERE operator = :operator AND origin = :origin AND country = :country AND party = :party
  AND check_in BETWEEN :first_day AND :last_day AND nights BETWEEN :min_nights AND :max_nights
  AND gone = 0 AND last_seen < :now
  AND NOT EXISTS (
      SELECT 1 FROM cuts
      WHERE cuts.operator = stays.operator AND cuts.origin = stays.origin
        AND cuts.country = stays.country AND cuts.party = stays.party
        AND cuts.check_in = stays.check_in AND cuts.seen_at = :now AND cuts.price <= stays.price)
  AND NOT EXISTS (
      SELECT 1 FROM stays AS listed
      WHERE listed.operator = stays.operator AND listed.origin = stays.origin
        AND listed.country = stays.country AND listed.party = stays.party
        AND listed.hotel_id = stays.hotel_id AND listed.check_in = stays.check_in
        AND listed.last_seen = :now)
"""

_STARS_ELSEWHERE = """
SELECT max(stars) FROM stays AS same
WHERE same.country = stays.country AND same.hotel_key = stays.hotel_key
"""


@dataclass(frozen=True, slots=True)
class Saved:
    new: int
    changed: int
    gone: int


@dataclass(frozen=True, slots=True)
class Filters:
    origin: str
    country: str
    first_day: date | None = None
    last_day: date | None = None
    min_nights: int | None = None
    max_nights: int | None = None
    min_stars: int | None = None
    min_meal: str | None = None
    max_price: int | None = None
    confirmed: bool = False
    party: Party = COUPLE

    @property
    def route(self) -> "Filters":
        """The same question without the wishes about hotel, meals and places."""
        return replace(self, min_stars=None, min_meal=None, confirmed=False)


@dataclass(frozen=True, slots=True)
class PricePoint:
    seen_at: datetime
    price: int
    meal_text: str
    room: str
    departure: str | None


@dataclass(frozen=True, slots=True)
class Cut:
    """An operator's list for a day that was read only up to a price."""

    operator: str
    check_in: date
    min_nights: int
    max_nights: int
    price: int


@dataclass(frozen=True, slots=True)
class Offer:
    """A stored stay with what the index knows about its price."""

    id: int
    operator: str
    hotel_key: str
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
    departure: str | None  # None in a database upgraded from version 0
    programme: str
    price: int
    previous_price: int | None
    url: str
    last_seen: datetime


@dataclass(frozen=True, slots=True)
class Watch:
    """A search, or one hotel of it, that is read again and again for news about its prices."""

    id: int
    trip: Trip
    hotel_key: str | None
    hotel: str | None
    min_stars: int | None
    min_meal: str | None
    confirmed: bool
    # Whatever is cheaper than this is news; without it, any stay that gets cheaper.
    max_price: int | None
    created_at: datetime
    # The cheapest price that fitted when the watch was made.
    first_price: int | None = None

    @property
    def filters(self) -> Filters:
        trip = self.trip
        return Filters(
            trip.origin,
            trip.country,
            trip.first_day,
            trip.last_day,
            trip.min_nights,
            trip.max_nights,
            self.min_stars,
            self.min_meal,
            self.max_price,
            self.confirmed,
            trip.party,
        )


@dataclass(frozen=True, slots=True)
class News:
    """A stay that has become cheaper than anything a watch has told about it, or is new."""

    id: int
    watch_id: int
    item: str  # the hotel, or the day of the hotel, the news are about
    found_at: datetime
    operator: str
    hotel: str
    stars: int | None
    check_in: date
    nights: int
    meal: str
    price: int
    told: int | None  # None for a stay the watch has not seen before
    url: str


class Store:
    def __init__(self, path: Path) -> None:
        self._db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        try:
            self._db.execute("PRAGMA journal_mode = WAL")
            if self._version() < _VERSION:
                self._create()
        except sqlite3.Error:
            self._db.close()
            raise

    def close(self) -> None:
        self._db.close()

    def _version(self) -> int:
        return int(self._db.execute("PRAGMA user_version").fetchone()[0])

    def _create(self) -> None:
        """Makes the tables, or brings those of an older version up to date."""
        with self.transaction():
            version = self._version()
            if version == _VERSION:  # Another process was faster.
                return
            old = self._db.execute("SELECT 1 FROM sqlite_schema WHERE name = 'stays'").fetchone()
            # Version 1 lacks only whole tables, and the schema makes those that are missing.
            for statement in (_UPGRADE if old and version == 0 else _SCHEMA).split(";"):
                self._db.execute(statement)
            self._db.execute(f"PRAGMA user_version = {_VERSION}")

    @contextmanager
    def transaction(self) -> Iterator[None]:
        # IMMEDIATE takes the write lock before the first read, so a second process cannot
        # record the same price change twice.
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    def hold(self, operator: str, now: datetime, until: datetime, reason: str) -> str | None:
        """Reserves an operator. Returns the reason if somebody else already holds it."""
        with self.transaction():
            held = self._db.execute(
                "SELECT until, reason FROM holds WHERE operator = ? AND until > ?",
                (operator, _stamp(now)),
            ).fetchone()
            if held:
                until_local = datetime.fromisoformat(held["until"]).astimezone()
                return f"{held['reason']}, не раньше {until_local:%H:%M}"
            self._put_hold(operator, until, reason)
        return None

    def replace_hold(self, operator: str, until: datetime, reason: str) -> None:
        with self.transaction():
            self._put_hold(operator, until, reason)

    def _put_hold(self, operator: str, until: datetime, reason: str) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO holds VALUES (?, ?, ?)", (operator, _stamp(until), reason)
        )

    def release(self, operator: str, reason: str) -> None:
        """Lifts a hold unless it was replaced for another reason meanwhile."""
        self._db.execute("DELETE FROM holds WHERE operator = ? AND reason = ?", (operator, reason))

    def release_all(self, reason: str) -> None:
        self._db.execute("DELETE FROM holds WHERE reason = ?", (reason,))

    def save(
        self,
        operator: str,
        trip: Trip,
        stays: list[Stay],
        now: datetime,
        *,
        complete: bool,
        cuts: Mapping[date, int] = MappingProxyType({}),
    ) -> Saved:
        """Records what an operator offers now.

        Args:
            complete: every row could be read, so a missing stay may be called gone.
            cuts: days whose list was not read to its end, with the last price that was.
        """
        new = changed = gone = 0
        with self.transaction():
            for stay in stays:
                stay_id = self._upsert(operator, trip, stay, now)
                last = self._db.execute(
                    "SELECT price FROM prices WHERE stay_id = ? ORDER BY id DESC LIMIT 1",
                    (stay_id,),
                ).fetchone()
                if last and last["price"] == stay.price:
                    continue
                new += last is None
                changed += last is not None
                self._db.execute(
                    """INSERT INTO prices (stay_id, seen_at, price, meal_text, room, departure)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (stay_id, _stamp(now), stay.price, stay.meal_text, stay.room, stay.departure),
                )
            self._replace_cuts(operator, trip, cuts, now)
            if complete:
                gone = self._db.execute(_MARK_GONE, _question(operator, trip, now)).rowcount
            self._match_hotels(trip.country)
        return Saved(new, changed, gone)

    def _replace_cuts(
        self, operator: str, trip: Trip, cuts: Mapping[date, int], now: datetime
    ) -> None:
        question = _question(operator, trip, now)
        self._db.execute(
            """DELETE FROM cuts
               WHERE operator = :operator AND origin = :origin AND country = :country
                 AND party = :party AND check_in BETWEEN :first_day AND :last_day
                 AND min_nights >= :min_nights AND max_nights <= :max_nights""",
            question,
        )
        self._db.executemany(
            """INSERT INTO cuts VALUES (:operator, :origin, :country, :party, :check_in,
                                        :min_nights, :max_nights, :price, :now)""",
            [
                {**question, "check_in": day.isoformat(), "price": price}
                for day, price in cuts.items()
            ],
        )

    def _match_hotels(self, country: str) -> None:
        """Every answer brings names and resorts that may join hotels of the other operators."""
        rows = self._db.execute(
            # Beside max(), SQLite takes the other columns from the same row: the latest name.
            """SELECT operator, hotel_id, hotel, area, max(last_seen) FROM stays
               WHERE country = ? GROUP BY operator, hotel_id""",
            (country,),
        )
        keys = match_hotels(Hotel(*row[:4]) for row in rows)
        self._db.executemany(
            """UPDATE stays SET hotel_key = ?
               WHERE country = ? AND operator = ? AND hotel_id = ? AND hotel_key != ?""",
            [(key, country, hotel.operator, hotel.id, key) for hotel, key in keys.items()],
        )

    def _upsert(self, operator: str, trip: Trip, stay: Stay, now: datetime) -> int:
        row = self._db.execute(
            _UPSERT,
            {
                "operator": operator,
                "origin": trip.origin,
                "country": trip.country,
                "party": trip.party.code,
                "hotel_id": stay.hotel_id,
                "hotel_key": hotel_key(stay.hotel),
                "hotel": stay.hotel,
                "stars": stay.stars,
                "area": stay.area,
                "check_in": stay.check_in.isoformat(),
                "nights": stay.nights,
                "hotel_nights": stay.hotel_nights,
                "meal": stay.meal,
                "meal_text": stay.meal_text,
                "room": stay.room,
                "on_request": stay.on_request,
                "departure": stay.departure,
                "programme": stay.programme,
                "price": stay.price,
                "url": stay.url,
                "last_seen": _stamp(now),
            },
        ).fetchone()
        return int(row["id"])

    def current_key(self, country: str, key: str) -> str:
        """Follows an old link: a hotel changes its key when an operator with another name joins."""
        return self.current_keys(country).get(key, key)

    def current_keys(self, country: str) -> dict[str, str]:
        """The key each hotel has now, by any key it has had."""
        names = self._db.execute(
            "SELECT DISTINCT hotel, hotel_key FROM stays WHERE country = ?", (country,)
        )
        keys: dict[str, str] = {}
        for row in names:
            keys.setdefault(hotel_key(row["hotel"]), row["hotel_key"])
        return keys

    def hotels(self, country: str) -> dict[str, str]:
        """Every name a hotel of the country was listed under, with the key of the hotel now."""
        rows = self._db.execute(
            "SELECT DISTINCT hotel, hotel_key FROM stays WHERE country = ? ORDER BY hotel",
            (country,),
        )
        return {row["hotel"]: row["hotel_key"] for row in rows}

    def offers(self, filters: Filters, now: datetime, hotel_key: str | None = None) -> list[Offer]:
        """Current offers that match, cheapest first.

        The price limit is not applied here: it is for a stay, and the dearer offers of the same
        stay are still worth seeing beside the cheapest, see compare().
        """
        meals = MEALS[MEALS.index(filters.min_meal) :] if filters.min_meal else ()
        conditions: list[tuple[str, object]] = [
            ("origin = ?", filters.origin),
            ("country = ?", filters.country),
            ("party = ?", filters.party.code),
            ("last_seen >= ?", _stamp(now - FRESH_FOR)),
            ("check_in >= ?", filters.first_day and filters.first_day.isoformat()),
            ("check_in <= ?", filters.last_day and filters.last_day.isoformat()),
            ("nights >= ?", filters.min_nights),
            ("nights <= ?", filters.max_nights),
            (f"coalesce(stars, ({_STARS_ELSEWHERE})) >= ?", filters.min_stars),
            ("on_request = ?", 0 if filters.confirmed else None),
            ("hotel_key = ?", hotel_key),
            ("instr(?, ' ' || meal || ' ')", f" {' '.join(meals)} " if meals else None),
        ]
        used = [(sql, value) for sql, value in conditions if value is not None]
        rows = self._db.execute(
            f"""SELECT *, (SELECT price FROM prices WHERE stay_id = stays.id
                           ORDER BY id DESC LIMIT 1 OFFSET 1) AS previous_price
                FROM stays WHERE gone = 0 AND {" AND ".join(sql for sql, _ in used)}
                ORDER BY price, id""",
            [value for _, value in used],
        )
        return [_offer(row) for row in rows]

    def history(self, stay_id: int) -> list[PricePoint]:
        rows = self._db.execute("SELECT * FROM prices WHERE stay_id = ? ORDER BY id", (stay_id,))
        return [
            PricePoint(
                datetime.fromisoformat(row["seen_at"]),
                row["price"],
                row["meal_text"],
                row["room"],
                row["departure"],
            )
            for row in rows
        ]

    def cuts(self, filters: Filters, now: datetime) -> list[Cut]:
        """Where the lists behind the current offers of a route were cut."""
        rows = self._db.execute(
            """SELECT operator, check_in, min_nights, max_nights, price FROM cuts
               WHERE origin = ? AND country = ? AND party = ? AND seen_at >= ?""",
            (filters.origin, filters.country, filters.party.code, _stamp(now - FRESH_FOR)),
        )
        return [Cut(row[0], date.fromisoformat(row[1]), *row[2:]) for row in rows]

    def record_search(self, trip: Trip, now: datetime) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO searches VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                trip.origin,
                trip.country,
                trip.first_day.isoformat(),
                trip.last_day.isoformat(),
                trip.min_nights,
                trip.max_nights,
                _stamp(now),
                trip.party.code,
            ),
        )

    def searches(self, now: datetime) -> dict[Trip, datetime]:
        """When each search was last made, latest first, while its prices are still offers."""
        rows = self._db.execute(
            "SELECT * FROM searches WHERE finished_at >= ? ORDER BY finished_at DESC",
            (_stamp(now - FRESH_FOR),),
        )
        return {
            Trip(
                row["origin"],
                row["country"],
                date.fromisoformat(row["first_day"]),
                date.fromisoformat(row["last_day"]),
                row["min_nights"],
                row["max_nights"],
                Party.from_code(row["party"]),
            ): datetime.fromisoformat(row["finished_at"])
            for row in rows
        }

    def add_watch(self, watch: Watch) -> int | None:
        """Records a watch. Returns None when the same one is already kept."""
        if self.watching(watch):
            return None
        fields = {
            **_watch_fields(watch),
            "hotel": watch.hotel,
            "created_at": _stamp(watch.created_at),
            "first_price": watch.first_price,
        }
        row = self._db.execute(
            f"INSERT INTO watches ({', '.join(fields)}) "
            f"VALUES ({', '.join(f':{name}' for name in fields)}) RETURNING id",
            fields,
        ).fetchone()
        return int(row["id"])

    def watching(self, watch: Watch) -> bool:
        """Whether the same question is watched already, whatever the hotel is called now."""
        fields = _watch_fields(watch)
        same = " AND ".join(f"{name} IS :{name}" for name in fields)
        return bool(self._db.execute(f"SELECT 1 FROM watches WHERE {same}", fields).fetchone())

    def watches(self) -> list[Watch]:
        rows = self._db.execute("SELECT * FROM watches ORDER BY id")
        return [
            Watch(
                id=row["id"],
                trip=Trip(
                    row["origin"],
                    row["country"],
                    date.fromisoformat(row["first_day"]),
                    date.fromisoformat(row["last_day"]),
                    row["min_nights"],
                    row["max_nights"],
                    Party.from_code(row["party"]),
                ),
                hotel_key=row["hotel_key"],
                hotel=row["hotel"],
                min_stars=row["min_stars"],
                min_meal=row["min_meal"],
                confirmed=bool(row["confirmed"]),
                max_price=row["max_price"],
                created_at=datetime.fromisoformat(row["created_at"]),
                first_price=row["first_price"],
            )
            for row in rows
        ]

    def remove_watch(self, watch_id: int) -> None:
        with self.transaction():
            for table, column in (("news", "watch_id"), ("told", "watch_id"), ("watches", "id")):
                self._db.execute(f"DELETE FROM {table} WHERE {column} = ?", (watch_id,))

    def told(self, watch_id: int) -> dict[str, int]:
        """The lowest price a watch has told about each of its stays."""
        rows = self._db.execute("SELECT item, price FROM told WHERE watch_id = ?", (watch_id,))
        return {row["item"]: row["price"] for row in rows}

    def remember(self, watch_id: int, prices: Mapping[str, int]) -> None:
        """Takes these prices of a watch's stays as told."""
        self._db.executemany(
            "INSERT OR REPLACE INTO told VALUES (?, ?, ?)",
            [(watch_id, item, price) for item, price in prices.items()],
        )

    def tell(
        self, watch_id: int, changes: Iterable[tuple[str, Offer, int | None]], now: datetime
    ) -> list[News]:
        """Records news, and remembers their prices as told.

        Args:
            changes: the stay a watch tells about, its cheapest offer, and the price told before.
        """
        news = []
        for item, offer, told in changes:
            self.remember(watch_id, {item: offer.price})
            row = self._db.execute(
                """INSERT INTO news (watch_id, item, found_at, operator, hotel, stars, check_in,
                                     nights, meal, price, told, url)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *""",
                (
                    watch_id,
                    item,
                    _stamp(now),
                    offer.operator,
                    offer.hotel,
                    offer.stars,
                    offer.check_in.isoformat(),
                    offer.nights,
                    MEAL_NAMES.get(offer.meal or "", offer.meal_text),
                    offer.price,
                    told,
                    offer.url,
                ),
            ).fetchone()
            news.append(_news(row))
        return news

    def news(self, watch_id: int, limit: int) -> list[News]:
        """The latest news of a watch, latest first."""
        rows = self._db.execute(
            "SELECT * FROM news WHERE watch_id = ? ORDER BY id DESC LIMIT ?", (watch_id, limit)
        )
        return [_news(row) for row in rows]

    def news_since(self, moment: datetime) -> int:
        row = self._db.execute("SELECT count(*) FROM news WHERE found_at >= ?", (_stamp(moment),))
        return int(row.fetchone()[0])

    def take_unsent(self) -> list[News]:
        """News for a message. Taken in one step, so that two copies never send the same."""
        with self.transaction():
            rows = self._db.execute("SELECT * FROM news WHERE sent = 0 ORDER BY id").fetchall()
            self._db.execute("UPDATE news SET sent = 1 WHERE sent = 0")
        return [_news(row) for row in rows]

    def return_unsent(self, news: Iterable[News]) -> None:
        """Puts back the news of a message that did not go, to be sent with the next one."""
        self._db.executemany("UPDATE news SET sent = 0 WHERE id = ?", [(item.id,) for item in news])

    def mark_all_sent(self) -> None:
        self._db.execute("UPDATE news SET sent = 1 WHERE sent = 0")

    def setting(self, name: str) -> str | None:
        row = self._db.execute("SELECT value FROM settings WHERE name = ?", (name,)).fetchone()
        return None if row is None else str(row["value"])

    def put_settings(self, values: Mapping[str, str]) -> None:
        self._db.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)", values.items())

    def drop_settings(self, *names: str) -> None:
        self._db.executemany("DELETE FROM settings WHERE name = ?", [(name,) for name in names])


def _watch_fields(watch: Watch) -> dict[str, object]:
    trip = watch.trip
    return {
        "origin": trip.origin,
        "country": trip.country,
        "first_day": trip.first_day.isoformat(),
        "last_day": trip.last_day.isoformat(),
        "min_nights": trip.min_nights,
        "max_nights": trip.max_nights,
        "party": trip.party.code,
        "hotel_key": watch.hotel_key,
        "min_stars": watch.min_stars,
        "min_meal": watch.min_meal,
        "confirmed": int(watch.confirmed),
        "max_price": watch.max_price,
    }


def _news(row: sqlite3.Row) -> News:
    return News(
        id=row["id"],
        watch_id=row["watch_id"],
        item=row["item"],
        found_at=datetime.fromisoformat(row["found_at"]),
        operator=row["operator"],
        hotel=row["hotel"],
        stars=row["stars"],
        check_in=date.fromisoformat(row["check_in"]),
        nights=row["nights"],
        meal=row["meal"],
        price=row["price"],
        told=row["told"],
        url=row["url"],
    )


def _offer(row: sqlite3.Row) -> Offer:
    return Offer(
        id=row["id"],
        operator=row["operator"],
        hotel_key=row["hotel_key"],
        hotel=row["hotel"],
        stars=row["stars"],
        area=row["area"],
        check_in=date.fromisoformat(row["check_in"]),
        nights=row["nights"],
        hotel_nights=row["hotel_nights"],
        meal=row["meal"],
        meal_text=row["meal_text"],
        room=row["room"],
        on_request=bool(row["on_request"]),
        departure=row["departure"],
        programme=row["programme"],
        price=row["price"],
        previous_price=row["previous_price"],
        url=row["url"],
        last_seen=datetime.fromisoformat(row["last_seen"]),
    )


def _question(operator: str, trip: Trip, now: datetime) -> dict[str, object]:
    return {
        "operator": operator,
        "origin": trip.origin,
        "country": trip.country,
        "party": trip.party.code,
        "first_day": trip.first_day.isoformat(),
        "last_day": trip.last_day.isoformat(),
        "min_nights": trip.min_nights,
        "max_nights": trip.max_nights,
        "now": _stamp(now),
    }


def _stamp(moment: datetime) -> str:
    # One width and one timezone, so text comparison in SQL is time comparison.
    return moment.astimezone(UTC).isoformat(timespec="microseconds")
