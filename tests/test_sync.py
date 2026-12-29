import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from samo_site import DAY, Site, Tour

from tour_parser.models import OPERATORS, Trip
from tour_parser.store import Cut, Filters, Offer, Store
from tour_parser.sync import Report, sync

TRIP = Trip("ALA", "AE", DAY, DAY + timedelta(days=6), 7, 7)


def run(store: Store, http: httpx.AsyncClient, max_pages: int = 1) -> dict[str, Report]:
    reports: list[Report] = []
    asyncio.run(sync(store, http, TRIP, max_pages, reports.append, interval=0))
    return {report.operator.slug: report for report in reports}


def offers(store: Store) -> list[Offer]:
    return store.offers(Filters("ALA", "AE"), datetime.now(UTC))


def cuts(store: Store) -> list[Cut]:
    return store.cuts(Filters("ALA", "AE"), datetime.now(UTC))


def test_prices_of_all_operators_end_up_in_one_index(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site]
) -> None:
    sites["selfie"].tours = [Tour(price=700_000)]
    sites["kompas"].tours = [Tour(hotel_id="900", cell="SUN BAY. 4* (Coast)", price=600_000)]
    reports = run(store, http)
    assert [(offer.operator, offer.price) for offer in offers(store)] == [
        ("kompas", 600_000),
        ("selfie", 700_000),
    ]
    assert len({offer.hotel_key for offer in offers(store)}) == 1
    assert reports["funsun"].found == 0 and reports["funsun"].problem is None


def test_every_day_is_asked_separately(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site]
) -> None:
    site = sites["kompas"]
    site.page_size = 2
    days = [DAY, DAY, DAY, DAY + timedelta(days=6)]
    site.tours = [Tour(hotel_id=str(n), check_in=day, price=100 + n) for n, day in enumerate(days)]
    report = run(store, http)["kompas"]
    # The last day is reached although the first one alone is longer than a page.
    assert [offer.price for offer in offers(store)] == [100, 101, 103]
    assert report.note == "только самые дешёвые на каждый день"
    # The first day was cut after its second price, the last one was read to the end.
    assert [(cut.check_in, cut.price) for cut in cuts(store)] == [(DAY, 101)]
    asked = [(search["CHECKIN_BEG"], search["CHECKIN_END"]) for search in site.searches]
    assert asked == [(f"{DAY + timedelta(days=n):%Y%m%d}",) * 2 for n in range(7)]


def test_further_pages_are_read_up_to_the_limit(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site]
) -> None:
    site = sites["selfie"]
    site.page_size = 1
    site.tours = [Tour(hotel_id=str(n), price=100 + n) for n in range(3)]
    report = run(store, http, max_pages=2)["selfie"]
    assert (report.found, report.note) == (2, "только самые дешёвые на каждый день")
    report = run(store, http, max_pages=3)["selfie"]
    assert (report.found, report.note, cuts(store)) == (3, "", [])


def test_a_silently_cut_list_does_not_count_as_complete(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tour_parser.samo._ROW_LIMIT", 2)
    sites["funsun"].row_limit = 2
    sites["funsun"].tours = [Tour(hotel_id=str(n)) for n in range(5)]
    report = run(store, http)["funsun"]
    assert (report.found, report.note) == (2, "только самые дешёвые на каждый день")


def test_the_cheapest_room_represents_a_stay(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site]
) -> None:
    sites["selfie"].tours = [Tour(price=9, room="Suite / 2AD"), Tour(price=5, room="Attic / 2AD")]
    run(store, http)
    [offer] = offers(store)
    assert (offer.price, offer.room) == (5, "Attic")


def test_one_broken_operator_does_not_stop_the_others(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site]
) -> None:
    sites["selfie"].status = 500
    sites["kompas"].tours = [Tour()]
    reports = run(store, http)
    assert reports["selfie"].problem == "HTTP 500"
    assert reports["kompas"].found == 1
    sites["selfie"].status = 200
    assert run(store, http)["selfie"].problem is None


def test_an_operator_that_refuses_is_left_alone(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site]
) -> None:
    sites["selfie"].status = 403
    assert "403" in (run(store, http)["selfie"].problem or "")
    sites["selfie"].requests.clear()
    assert "HTTP 403, не раньше" in (run(store, http)["selfie"].problem or "")
    assert sites["selfie"].requests == []


def test_a_second_sync_does_not_double_the_load(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site]
) -> None:
    now = datetime.now(UTC)
    for operator in OPERATORS:
        store.hold(operator.slug, now, now + timedelta(minutes=10), "цены уже читаются")
    reports = run(store, http)
    assert all("цены уже читаются" in (report.problem or "") for report in reports.values())
    assert not any(site.requests for site in sites.values())


def test_a_killed_sync_frees_the_operator_when_its_hold_expires(
    store: Store, http: httpx.AsyncClient
) -> None:
    now = datetime.now(UTC)
    store.hold("selfie", now - timedelta(minutes=11), now - timedelta(minutes=1), "x")
    assert run(store, http)["selfie"].problem is None


def test_an_unreadable_row_leaves_missing_stays_on_sale(
    store: Store, http: httpx.AsyncClient, sites: dict[str, Site]
) -> None:
    kept, missing = Tour(hotel_id="1"), Tour(hotel_id="2", cell="Lagoon 4* (Beach)")
    sites["selfie"].tours = [kept, missing]
    run(store, http)
    sites["selfie"].tours = [kept, replace(missing, cell="?")]
    report = run(store, http)["selfie"]
    assert report.saved is not None and report.saved.gone == 0
    assert "пропущено строк: 1" in report.note
    sites["selfie"].tours = [kept]
    assert (saved := run(store, http)["selfie"].saved) is not None and saved.gone == 1
