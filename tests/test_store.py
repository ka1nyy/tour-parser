import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from tour_parser.models import Stay, Trip
from tour_parser.party import Party
from tour_parser.store import Cut, Filters, PricePoint, Store

DAY = date(2027, 1, 6)
MORNING = datetime(2026, 12, 23, 8, tzinfo=UTC)
HOUR = timedelta(hours=1)
TRIP = Trip("ALA", "AE", DAY, DAY + timedelta(days=6), 7, 7)
STAY = Stay(
    hotel_id="1",
    hotel="Sun Bay",
    stars=4,
    area="Beach",
    check_in=DAY,
    nights=7,
    hotel_nights=7,
    meal="BB",
    meal_text="BB",
    room="Standard",
    on_request=False,
    departure="03:00",
    programme="Coast (block)",
    price=500,
    url="https://x",
)


def prices(store: Store, now: datetime, **filters: object) -> list[int]:
    found = store.offers(Filters("ALA", "AE", **filters), now)
    return [offer.price for offer in found]


def test_history_grows_only_when_the_price_changes(store: Store) -> None:
    for hours, price in enumerate([500, 500, 450, 500]):
        saved = store.save(
            "kompas",
            TRIP,
            [replace(STAY, price=price, room=f"Room {hours}", departure=f"0{hours}:00")],
            MORNING + hours * HOUR,
            complete=True,
        )
        assert (saved.new, saved.changed) == (int(hours == 0), int(hours in (2, 3)))
    [offer] = store.offers(Filters("ALA", "AE"), MORNING + 3 * HOUR)
    assert (offer.price, offer.previous_price, offer.last_seen) == (500, 450, MORNING + 3 * HOUR)
    assert store.history(offer.id) == [
        PricePoint(MORNING, 500, "BB", "Room 0", "00:00"),
        PricePoint(MORNING + 2 * HOUR, 450, "BB", "Room 2", "02:00"),
        PricePoint(MORNING + 3 * HOUR, 500, "BB", "Room 3", "03:00"),
    ]


def test_another_meal_plan_at_the_same_price_is_the_same_offer(store: Store) -> None:
    store.save("kompas", TRIP, [STAY], MORNING, complete=True)
    half_board = replace(STAY, meal="HB", meal_text="Half Board")
    saved = store.save("kompas", TRIP, [half_board], MORNING + HOUR, complete=True)
    assert (saved.new, saved.changed, saved.gone) == (0, 0, 0)
    [offer] = store.offers(Filters("ALA", "AE"), MORNING + HOUR)
    assert (offer.meal, offer.meal_text) == ("HB", "Half Board")


def test_a_cut_list_removes_only_what_it_would_have_shown(store: Store) -> None:
    cheap, dear = replace(STAY, price=400), replace(STAY, hotel_id="2", hotel="Lagoon", price=900)
    store.save("kompas", TRIP, [cheap, dear], MORNING, complete=True)
    saved = store.save("kompas", TRIP, [], MORNING + HOUR, complete=True, cuts={DAY: 600})
    assert saved.gone == 1
    assert prices(store, MORNING + HOUR) == [900]


def test_a_cut_is_remembered_until_the_list_is_read_to_its_end(store: Store) -> None:
    route, longer = Filters("ALA", "AE"), replace(TRIP, max_nights=9)
    store.save("kompas", TRIP, [], MORNING, complete=True, cuts={DAY: 600})
    assert store.cuts(route, MORNING) == [Cut("kompas", DAY, 7, 7, 600)]
    assert store.cuts(route, MORNING + 25 * HOUR) == []
    assert store.cuts(replace(route, party=Party(3)), MORNING) == []
    for elsewhere in (
        replace(longer, first_day=DAY + timedelta(days=1)),
        replace(longer, min_nights=8),
    ):
        store.save("kompas", elsewhere, [], MORNING, complete=True)
    assert len(store.cuts(route, MORNING)) == 1
    store.save("kompas", longer, [], MORNING, complete=True)
    assert store.cuts(route, MORNING) == []


def test_only_a_complete_answer_removes_missing_stays(store: Store) -> None:
    store.save("kompas", TRIP, [STAY], MORNING, complete=True)
    assert store.save("kompas", TRIP, [], MORNING + HOUR, complete=False).gone == 0
    assert prices(store, MORNING + HOUR) == [500]
    assert store.save("kompas", TRIP, [], MORNING + HOUR, complete=True).gone == 1
    assert prices(store, MORNING + HOUR) == []


def test_another_length_of_stay_does_not_replace_the_known_one(store: Store) -> None:
    store.save("kompas", TRIP, [STAY], MORNING, complete=True)
    longer = replace(TRIP, max_nights=9)
    cheaper = replace(STAY, nights=9, hotel_nights=9, price=450)
    assert store.save("kompas", longer, [cheaper], MORNING + HOUR, complete=True).gone == 0
    assert prices(store, MORNING + HOUR) == [450, 500]


def test_an_answer_says_nothing_about_what_was_not_asked(store: Store) -> None:
    store.save("kompas", TRIP, [STAY], MORNING, complete=True)
    others = [
        ("selfie", TRIP),
        ("kompas", replace(TRIP, origin="NQZ")),
        ("kompas", replace(TRIP, country="EG")),
        ("kompas", replace(TRIP, first_day=DAY + timedelta(days=1))),
        ("kompas", replace(TRIP, last_day=DAY - timedelta(days=1))),
        ("kompas", replace(TRIP, min_nights=8, max_nights=9)),
        ("kompas", replace(TRIP, party=Party(2, (7,)))),
    ]
    for operator, trip in others:
        assert store.save(operator, trip, [], MORNING + HOUR, complete=True).gone == 0
    assert prices(store, MORNING + HOUR) == [500]


def test_a_stay_that_returns_keeps_its_history(store: Store) -> None:
    store.save("kompas", TRIP, [STAY], MORNING, complete=True)
    store.save("kompas", TRIP, [], MORNING + HOUR, complete=True)
    saved = store.save("kompas", TRIP, [replace(STAY, price=400)], MORNING + HOUR, complete=True)
    assert (saved.new, saved.changed) == (0, 1)
    [offer] = store.offers(Filters("ALA", "AE"), MORNING + HOUR)
    assert offer.previous_price == 500


def test_prices_older_than_a_day_are_not_offered(store: Store) -> None:
    store.save("kompas", TRIP, [STAY], MORNING, complete=True)
    assert prices(store, MORNING + 24 * HOUR) == [500]
    assert prices(store, MORNING + 25 * HOUR) == []


def test_an_old_link_leads_to_the_hotel_after_another_operator_joins(store: Store) -> None:
    store.save("kompas", TRIP, [replace(STAY, hotel="Sun Bay Hotel")], MORNING, complete=True)
    [alone] = store.offers(Filters("ALA", "AE"), MORNING)
    renamed = replace(STAY, hotel_id="77", hotel="Moon (ex. Sun Bay)", price=700)
    store.save("selfie", TRIP, [renamed], MORNING, complete=True)
    key = store.current_key("AE", alone.hotel_key)
    assert key != alone.hotel_key
    assert [offer.price for offer in store.offers(Filters("ALA", "AE"), MORNING, key)] == [500, 700]


def test_stars_left_out_by_one_operator_are_known_from_another(store: Store) -> None:
    store.save("kompas", TRIP, [replace(STAY, stars=None)], MORNING, complete=True)
    assert prices(store, MORNING, min_stars=4) == []
    store.save("selfie", TRIP, [replace(STAY, price=600)], MORNING, complete=True)
    assert prices(store, MORNING, min_stars=4) == [500, 600]
    assert prices(store, MORNING, min_stars=5) == []


def test_prices_of_different_parties_never_mix(store: Store) -> None:
    family = Party(2, (3, 7))
    store.save("kompas", TRIP, [STAY], MORNING, complete=True)
    dearer = replace(STAY, price=800)
    saved = store.save("kompas", replace(TRIP, party=family), [dearer], MORNING, complete=True)
    assert (saved.new, saved.changed) == (1, 0)
    assert prices(store, MORNING) == [500]
    assert prices(store, MORNING, party=family) == [800]
    assert prices(store, MORNING, party=Party(2, (3, 8))) == []
    store.record_search(replace(TRIP, party=family), MORNING)
    assert list(store.searches(MORNING)) == [replace(TRIP, party=family)]


VERSION_0 = """
CREATE TABLE stays (
    id INTEGER PRIMARY KEY, operator TEXT NOT NULL, origin TEXT NOT NULL, country TEXT NOT NULL,
    hotel_id TEXT NOT NULL, hotel_key TEXT NOT NULL, hotel TEXT NOT NULL, stars INTEGER,
    area TEXT NOT NULL, check_in TEXT NOT NULL, nights INTEGER NOT NULL,
    hotel_nights INTEGER NOT NULL, meal TEXT, meal_text TEXT NOT NULL, room TEXT NOT NULL,
    on_request INTEGER NOT NULL, price INTEGER NOT NULL, url TEXT NOT NULL,
    last_seen TEXT NOT NULL, gone INTEGER NOT NULL DEFAULT 0,
    UNIQUE (operator, origin, country, hotel_id, check_in, nights, hotel_nights)
);
CREATE TABLE prices (
    id INTEGER PRIMARY KEY, stay_id INTEGER NOT NULL REFERENCES stays (id), seen_at TEXT NOT NULL,
    price INTEGER NOT NULL, meal_text TEXT NOT NULL, room TEXT NOT NULL
);
CREATE TABLE searches (
    origin TEXT NOT NULL, country TEXT NOT NULL, first_day TEXT NOT NULL, last_day TEXT NOT NULL,
    min_nights INTEGER NOT NULL, max_nights INTEGER NOT NULL, finished_at TEXT NOT NULL,
    PRIMARY KEY (origin, country, first_day, last_day, min_nights, max_nights)
);
CREATE TABLE holds (operator TEXT PRIMARY KEY, until TEXT NOT NULL, reason TEXT NOT NULL);
INSERT INTO stays VALUES (17, 'kompas', 'ALA', 'AE', '1', 'sun-bay', 'Sun Bay', 4, 'Beach',
    '2027-01-06', 7, 7, 'BB', 'BB', 'Attic', 0, 450, 'https://x',
    '2026-12-23T08:00:00.000000+00:00', 0);
INSERT INTO prices VALUES (1, 17, '2026-12-22T08:00:00.000000+00:00', 610, 'BB', 'Suite');
INSERT INTO prices VALUES (2, 17, '2026-12-23T08:00:00.000000+00:00', 450, 'BB', 'Attic');
INSERT INTO searches VALUES ('ALA', 'AE', '2027-01-06', '2027-01-12', 7, 7,
    '2026-12-23T08:00:00.000000+00:00');
"""


def test_an_older_database_keeps_its_history(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as old:
        old.executescript(VERSION_0)
    for _ in range(2):  # The second time there is nothing left to do.
        with closing(Store(path)) as store:
            [offer] = store.offers(Filters("ALA", "AE"), MORNING)
            assert (offer.price, offer.previous_price, offer.departure) == (450, 610, None)
            assert store.searches(MORNING) == {TRIP: MORNING}
    with closing(Store(path)) as store:
        saved = store.save("kompas", TRIP, [STAY], MORNING + HOUR, complete=True)
        assert (saved.new, saved.changed) == (0, 1)
        assert [(point.price, point.departure) for point in store.history(offer.id)] == [
            (610, None),
            (450, None),
            (500, "03:00"),
        ]


def test_a_database_of_version_1_gets_the_tables_for_watches(tmp_path: Path) -> None:
    path = tmp_path / "v1.db"
    with closing(Store(path)) as store:
        store.save("kompas", TRIP, [STAY], MORNING, complete=True)
    with closing(sqlite3.connect(path)) as old:
        for table in ("watches", "told", "news", "settings"):
            old.execute(f"DROP TABLE {table}")
        old.execute("PRAGMA user_version = 1")
    with closing(Store(path)) as store:
        assert store.watches() == [] and store.setting("x") is None
        assert prices(store, MORNING) == [500]


def test_filters(store: Store) -> None:
    garden, lagoon, harbour = (
        replace(STAY, hotel_id=name, hotel=name) for name in ("Garden", "Lagoon", "Harbour")
    )
    stays = [
        replace(garden, price=1, meal=None, meal_text="Chef's table", stars=None),
        replace(lagoon, price=2, meal="RO", meal_text="RO", stars=3),
        replace(harbour, price=3, meal="AI", meal_text="AI", stars=5),
        replace(STAY, price=4, check_in=DAY + timedelta(days=2)),
        replace(STAY, price=5, nights=9, on_request=True),
    ]
    trip = replace(TRIP, max_nights=9)
    store.save("kompas", trip, list(reversed(stays)), MORNING, complete=True)
    assert prices(store, MORNING) == [1, 2, 3, 4, 5]
    assert prices(store, MORNING, min_meal="BB") == [3, 4, 5]
    assert prices(store, MORNING, min_meal="UAI") == []
    assert prices(store, MORNING, min_stars=4) == [3, 4, 5]
    assert prices(store, MORNING, first_day=DAY + timedelta(days=1)) == [4]
    assert prices(store, MORNING, last_day=DAY) == [1, 2, 3, 5]
    assert prices(store, MORNING, min_nights=8) == [5]
    assert prices(store, MORNING, confirmed=True) == [1, 2, 3, 4]
    assert prices(store, MORNING, max_nights=8) == [1, 2, 3, 4]
