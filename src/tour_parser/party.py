"""Who travels. A price means nothing without it: children pay by age."""

import re
from dataclasses import dataclass

MAX_ADULTS = 4
MAX_CHILDREN = 3
MAX_AGE = 17

_ADULTS = ("одного", "двоих", "троих", "четверых")


@dataclass(frozen=True, slots=True)
class Party:
    adults: int
    ages: tuple[int, ...] = ()

    @property
    def size(self) -> int:
        return self.adults + len(self.ages)

    @property
    def code(self) -> str:
        """ "2" for a couple, "2+3,7" with children of three and seven."""
        return f"{self.adults}+{ages_text(self.ages)}" if self.ages else str(self.adults)

    @classmethod
    def from_code(cls, code: str) -> "Party":
        adults, _, ages = code.partition("+")
        return cls(int(adults), read_ages(ages))

    def __str__(self) -> str:
        """The end of "цены за …"."""
        adults = _ADULTS[self.adults - 1]
        if not self.ages:
            return adults
        adults += " взрослого" if self.adults == 1 else " взрослых"
        *others, oldest = self.ages
        years = "года" if oldest == 1 else "лет"
        if not others:
            return f"{adults} и ребёнка {f'{oldest} {years}' if oldest else 'до года'}"
        return f"{adults} и детей {', '.join(map(str, others))} и {oldest} {years}"


COUPLE = Party(2)


def read_ages(text: str) -> tuple[int, ...]:
    """Ages of the children, youngest first, from "7, 3" or "7 3"."""
    words = re.findall(r"[^\s,;]+", text)
    if any(not word.isdecimal() or int(word) > MAX_AGE for word in words):
        raise ValueError(f"возраст ребёнка — число от 0 до {MAX_AGE}, несколько через запятую")
    if len(words) > MAX_CHILDREN:
        raise ValueError(f"детей может быть не больше {MAX_CHILDREN}")
    return tuple(sorted(map(int, words)))


def ages_text(ages: tuple[int, ...]) -> str:
    return ",".join(map(str, ages))
