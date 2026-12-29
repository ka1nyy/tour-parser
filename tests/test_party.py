import pytest

from tour_parser.party import COUPLE, Party, read_ages


@pytest.mark.parametrize(
    ("party", "code", "text"),
    [
        (COUPLE, "2", "двоих"),
        (Party(1), "1", "одного"),
        (Party(2, (1,)), "2+1", "двоих взрослых и ребёнка 1 года"),
        (Party(1, (7,)), "1+7", "одного взрослого и ребёнка 7 лет"),
        (Party(3, (0,)), "3+0", "троих взрослых и ребёнка до года"),
        (Party(4, (2, 5, 11)), "4+2,5,11", "четверых взрослых и детей 2, 5 и 11 лет"),
    ],
)
def test_a_party_is_stored_and_named(party: Party, code: str, text: str) -> None:
    assert (party.code, str(party)) == (code, text)
    assert Party.from_code(code) == party


def test_ages_are_read_the_way_people_type_them() -> None:
    assert read_ages("") == ()
    assert read_ages(" 7, 3") == read_ages("3 7") == read_ages("7;3") == (3, 7)


@pytest.mark.parametrize("text", ["семь", "18", "-1", "3.5", "1,2,3,4"])
def test_ages_that_make_no_sense(text: str) -> None:
    with pytest.raises(ValueError, match=r"ребёнка|детей"):
        read_ages(text)
