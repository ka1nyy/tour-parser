import pytest

from tour_parser.rooms import non_refundable, room_class


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("STANDARD ROOM", "стандарт"),
        ("Superior Twin with Balcony", "супериор"),
        ("Deluxe. ", "делюкс"),
        ("Eco Room", "эконом"),
        ("Superior Studio", "студия"),
        ("Deluxe Suite Sea View", "сьют"),
        ("2 BEDROOM PANORAMA VIEW", "сьют"),
        ("Villa One Bedroom Private Pool", "вилла"),
        ("Classic Room (Basement Floor)", "без окна"),
        ("Economy Room No Window", "без окна"),
        ("Superior Room With Window", "супериор"),
        ("Sea View [DeluxeSV]", None),
        ("King Room", None),
    ],
)
def test_the_class_is_read_only_from_words_that_name_it(text: str, kind: str | None) -> None:
    assert room_class(text) == kind


@pytest.mark.parametrize(
    ("text", "refused"),
    [
        ("Standard Room Non-Refundable [Code]", True),
        ("STANDARD ROOM #NRF", True),
        ("Dubai (block) Non Refundable", True),
        ("Eco room NON REF", True),
        ("Standard Room", False),
        ("Refurbished Room", False),
    ],
)
def test_money_that_is_not_given_back(text: str, refused: bool) -> None:
    assert non_refundable(text) == refused
