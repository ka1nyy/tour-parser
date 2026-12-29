import csv
from itertools import combinations
from pathlib import Path

import pytest

from tour_parser.hotel_names import same_words
from tour_parser.hotels import Hotel, hotel_key, match_hotels


def keys_of(*entries: str) -> list[str]:
    """Matches entries written as "operator: name (resort)"."""
    hotels = []
    for number, entry in enumerate(entries):
        operator, _, printed = entry.partition(": ")
        name, _, area = printed.rpartition(" (")
        hotels.append(Hotel(operator, str(number), name, area.rstrip(")")))
    keys = match_hotels(hotels)
    return [keys[hotel] for hotel in hotels]


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Golden Dunes Hotel & Residences", "GOLDEN DUNES Residences"),
        ("Harbour Inn.", "Harbour Inn"),
        ("Palm Plaza (ex. Tulip Inn)", "Palm Plaza Hotel"),
        ("Palm Plaza (ex. Tulip Garden)", "Tulip Garden"),
        ("The Bay by Lotus Resort & Spa", "Lotus Bay"),
        ("Summer Land Senerity", "Summerland Serenity"),
        ("Çiçek Otel", "Cicek Hotel"),
        ("Lotus Pond Hotel, Autograph Collection", "Lotus Pond"),
        ("Lotus Pond Apt.", "Lotus Pond Hotel Apartments"),
    ],
)
def test_one_hotel_spelled_differently(one: str, other: str) -> None:
    first, second = keys_of(f"selfie: {one} (Beach)", f"kompas: {other} (Coast)")
    assert first == second


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Lotus Hotel", "Lotus Hotel Apartments"),
        ("Harbour Inn North", "Harbour Inn South"),
        ("Fortune Hotel", "Fortune Hotel 2"),
        ("Fortune 3", "Fortune 5"),
        ("Dubai Palace", "Sharjah Palace"),
        ("The Hotel", "Spa Resort"),
        ("Coral", "Royal"),
    ],
)
def test_different_hotels_stay_apart(one: str, other: str) -> None:
    first, second = keys_of(f"selfie: {one} (Beach)", f"kompas: {other} (Coast)")
    assert first != second


def test_an_operator_enters_a_hotel_once() -> None:
    keys = keys_of(
        "selfie: Lotus Garden (Beach)",
        "kompas: Lotus Garden Beach Club (Beach)",
        "kompas: Lotus Garden (Beach)",
    )
    assert keys[0] == keys[2] != keys[1]


def test_an_operator_may_list_a_hotel_twice_under_one_name() -> None:
    keys = keys_of(
        "kompas: Lotus Garden (Beach)", "kompas: LOTUS GARDEN HOTEL (Coast)", "selfie: Lotus (Bay)"
    )
    assert keys[0] == keys[1]


def test_the_hotel_and_the_resort_of_one_complex_are_different() -> None:
    keys = keys_of(
        "funsun: Lotus Garden Hotel (Beach)",
        "funsun: Lotus Garden Resort (Beach)",
        "kompas: Lotus Garden Resort (Beach)",
        "selfie: Lotus Garden Hotel (Beach)",
    )
    assert keys[0] == keys[3] != keys[1] == keys[2]


def test_resorts_are_learnt_from_hotels_with_equal_names() -> None:
    doubtful = ("funsun: Lotus Pond (Патонг)", "selfie: Lotus Pond Beach Club (Patong)")
    *_, first, second = keys_of("funsun: Amber (Карон)", "selfie: Amber (Karon)", *doubtful)
    assert first != second
    *_, first, second = keys_of("funsun: Amber (Патонг)", "selfie: Amber (Patong)", *doubtful)
    assert first == second


def test_an_age_limit_tells_two_hotels_of_one_place_apart() -> None:
    keys = keys_of(
        "funsun: Lotus Garden - Adult Only (Beach)",
        "funsun: Lotus Garden (Beach)",
        "kompas: Lotus Garden (Beach)",
        "kompas: LOTUS GARDEN 16+ (Beach)",
    )
    assert keys[0] == keys[3] != keys[1] == keys[2]


def test_the_key_is_the_first_of_the_names() -> None:
    assert hotel_key("Moon & Sun (ex. Çiçek)") == "moon-sun-ex-çiçek"
    assert keys_of("selfie: Zurich (Beach)", "kompas: AHC (ex. Zurich) (Beach)") == [
        "ahc-ex-zurich",
        "ahc-ex-zurich",
    ]


def test_small_differences_of_names_are_not_worth_showing() -> None:
    assert same_words("THE LOTUS HOTEL & SPA", "Lotus")
    assert not same_words("Lotus", "Lotus Beach")


@pytest.fixture(scope="module")
def real() -> dict[str, dict[Hotel, str]]:
    """Names and resorts as the operators printed them in December 2026, by country.

    Entries with the same number are one hotel.
    """
    countries: dict[str, dict[Hotel, str]] = {}
    with (Path(__file__).parent / "hotel_names.csv").open(encoding="utf-8") as file:
        for line, row in enumerate(csv.DictReader(file)):
            hotel = Hotel(row["operator"], str(line), row["name"], row["area"])
            countries.setdefault(row["country"], {})[hotel] = row["hotel"]
    return countries


def test_real_names(real: dict[str, dict[Hotel, str]]) -> None:
    found, missed, wrong = 0, [], []
    for hotels in real.values():
        keys = match_hotels(hotels)
        for one, other in combinations(hotels, 2):
            same, joined = hotels[one] == hotels[other], keys[one] == keys[other]
            if same and joined:
                found += 1
            elif same:
                missed.append((one, other))
            elif joined:
                wrong.append((one, other))
    assert len(wrong) <= 1, wrong
    assert found >= 0.95 * (found + len(missed)), missed


@pytest.mark.parametrize(
    ("country", "one", "other"),
    [
        ("AE", "Hyatt Regency Creek Heights Residences", "Hyatt Regency Dubai Creek Heights"),
        ("AE", "Le Meridien Abu Dhabi", "Le Royal Meridien Abu Dhabi"),
        ("AE", "The Abu Dhabi EDITION", "The Dubai Edition"),
        ("AE", "Al Hamra Residence", "Al Hamra Village Hotel"),
        ("AE", "Mirage Bab Al Bahr Beach Hotel", "Mirage Bab Al Bahr Beach Resort"),
        (
            "AE",
            "Millennium Central Downtown",
            "Copthorne Downtown Abu Dhabi (ex.Millennium Central Downtown)",
        ),
        ("AE", "W Abu Dhabi – Yas Island", "Hilton Abu Dhabi Yas Island"),
        ("AE", "Royal Hotel", "Sahara Beach Resort and Spa (Ex: Royal Beach Resort)"),
        ("TR", "EMIN HOTEL LALELI", "Emin 2 Laleli"),
        ("TH", "Kantary Bay", "KANTARY BAY HOTEL RAYONG"),
        ("TH", "LA FLORA KHAO LAK", "La Flora Patong"),
        ("EG", "Cleopatra Luxury Resort", "Cleopatra Luxury Resort Sharm El Sheikh - Adult Only"),
    ],
)
def test_real_traps(real: dict[str, dict[Hotel, str]], country: str, one: str, other: str) -> None:
    keys = {hotel.name: key for hotel, key in match_hotels(real[country]).items()}
    assert keys[one] != keys[other]
