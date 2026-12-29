"""Finds out which entries of different operators are one and the same hotel.

Operators do not agree on names: "Zurich Hotel" is "AHC Old City Hotel (ex. Zurich Hotel)" at
another one, and "Khaolak" is "Khao Lak". So names are compared word by word, and a word counts for
as much as it tells: "Battuta" says a lot, "Dubai" or "Beach" little, "Hotel" nothing.

1. The likeness of two names is the weight of their common words out of the weight of all words.
2. It goes up when both operators place such hotels in the same resort, and down when only one name
   says "adults only", "apartments" or a number.
3. The most alike entries are joined first, and an operator enters a hotel once. "Hyatt Regency
   Dubai" finds its own name before "Hyatt Regency Dubai Creek Heights" can take its place.
"""

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import partial
from itertools import combinations, pairwise, product

from tour_parser.hotel_names import Name, NameReader, Words

# Chosen on 1563 pairs of hotels, see docs/how-it-works.md.
_SAME_HOTEL = 0.7
_COMMON_WORD = 0.3
_SAME_RESORT = 0.15
_FORMER_NAME = 0.1
_OTHER_TRAIT = 0.3
_OTHER_KIND = 0.05
_SAME_WORD = 0.75

type _Place = tuple[str, str]


@dataclass(frozen=True, slots=True, order=True)
class Hotel:
    """A hotel as one operator lists it."""

    operator: str
    id: str
    name: str
    area: str


def hotel_key(name: str) -> str:
    """A name as it stands in the address of a page."""
    return "-".join(re.findall(r"\w+", name.casefold()))


def match_hotels(hotels: Iterable[Hotel]) -> dict[Hotel, str]:
    """Gives every entry of one country a key that all entries of the same hotel share."""
    groups = _Matcher(sorted(hotels)).groups()
    return {hotel: min(hotel_key(entry.name) for entry in groups[hotel]) for hotel in groups}


class _Matcher:
    def __init__(self, hotels: list[Hotel]) -> None:
        self._reader = NameReader(hotel.area for hotel in hotels)
        self._names = {hotel: self._reader.read(hotel.name) for hotel in hotels}
        printed = {(hotel.operator, name.words) for hotel, name in self._names.items()}
        self._uses = Counter(word for _, words in printed for word in words)
        self._printed = len(printed)
        self._resorts = _Resorts(self._places_of_equal_names())

    def groups(self) -> dict[Hotel, list[Hotel]]:
        """The entries of each entry's hotel."""
        groups = {hotel: [hotel] for hotel in self._names}
        for one, other in self._most_alike_first():
            first, second = groups[one], groups[other]
            if first is not second and all(self._fit(*pair) for pair in product(first, second)):
                first += second
                groups.update(dict.fromkeys(second, first))
        return groups

    def _most_alike_first(self) -> list[tuple[Hotel, Hotel]]:
        scored = [(-self._likeness(*pair), pair) for pair in self._candidates()]
        return [pair for score, pair in sorted(scored) if -score >= _SAME_HOTEL]

    def _candidates(self) -> set[tuple[Hotel, Hotel]]:
        """Entries that share a telling word, or any word if one of them has nothing better."""
        by_word = defaultdict(list)
        for hotel, name in self._names.items():
            for word in {word for words in name.all for word in self._index_words(words)}:
                by_word[word].append(hotel)
        return {pair for hotels in by_word.values() for pair in combinations(hotels, 2)}

    def _index_words(self, words: Words) -> set[str]:
        telling = set(filter(self._reader.is_telling, words))
        return (telling or set(words)) | {first + second for first, second in pairwise(words)}

    def _fit(self, one: Hotel, other: Hotel) -> bool:
        """An operator has two entries for one hotel only when it repeats the name."""
        name, twin = self._names[one], self._names[other]
        return one.operator != other.operator or (
            set(name.words) == set(twin.words)
            and name.traits == twin.traits
            and not _hotel_and_resort(name, twin)
        )

    def _likeness(self, one: Hotel, other: Hotel) -> float:
        name, twin = self._names[one], self._names[other]
        by_any_name = max(self._common_weight(*pair) for pair in product(name.all, twin.all))
        return (
            max(self._common_weight(name.words, twin.words), by_any_name - _FORMER_NAME)
            + _SAME_RESORT * self._resorts.likeness(one, other)
            - _OTHER_TRAIT * len(name.traits ^ twin.traits)
            - _OTHER_KIND * _hotel_and_resort(name, twin)
        )

    def _common_weight(self, one: Words, other: Words) -> float:
        """How much of two names is the same, from 0 to 1."""
        one = self._respell(one, other)
        other = self._respell(other, one)
        common, extra = set(one) & set(other), set(one) ^ set(other)
        # Extra words on one side only were left out by the other. On both sides they replace
        # each other, as in "Dubai Edition" and "Abu Dhabi Edition", and tell the hotels apart.
        left_out = extra <= set(one) or extra <= set(other)
        same = math.fsum(map(self._weight, common))
        return same / (same + math.fsum(map(self._weight if left_out else self._rarity, extra)))

    def _respell(self, words: Words, model: Words) -> Words:
        """Writes "summer land" as "summerland" and "senerity" as "serenity" if the model does."""
        for first, second in pairwise(words):
            if first + second in model:
                words = (*(word for word in words if word not in (first, second)), first + second)
        if not any(self._reader.is_telling(word) for word in words if word in model):
            return words  # A misspelt word never decides alone.
        unknown = [word for word in model if word not in words]
        return tuple(
            word if word in model else next(filter(partial(_same_word, word), unknown), word)
            for word in words
        )

    def _weight(self, word: str) -> float:
        return self._rarity(word) * (1 if self._reader.is_telling(word) else _COMMON_WORD)

    def _rarity(self, word: str) -> float:
        """1 for a word of a single name, close to 0 for a word that all names have."""
        return 1 - math.log(max(1, self._uses[word])) / math.log(self._printed + 1)

    def _places_of_equal_names(self) -> Iterable[set[_Place]]:
        places = defaultdict(set)
        for hotel, name in self._names.items():
            if any(map(self._reader.is_telling, name.words)):
                places[frozenset(name.words)].add((hotel.operator, hotel.area))
        return places.values()


class _Resorts:
    """Learns from equal names that "Патонг" of one operator is "Patong" of another."""

    def __init__(self, places_of_one_hotel: Iterable[set[_Place]]) -> None:
        self._together: Counter[frozenset[_Place]] = Counter()
        self._met: Counter[tuple[_Place, str]] = Counter()
        for places in places_of_one_hotel:
            for one, other in combinations(places, 2):
                self._together[frozenset((one, other))] += 1
                self._met[one, other[0]] += 1
                self._met[other, one[0]] += 1

    def likeness(self, one: Hotel, other: Hotel) -> float:
        """How often the two labels stand for one place, from 0 to 1."""
        here, there = (one.operator, one.area), (other.operator, other.area)
        met = min(self._met[here, other.operator], self._met[there, one.operator])
        return self._together[frozenset((here, there))] / max(1, met)


def _hotel_and_resort(one: Name, other: Name) -> bool:
    """The Hotel and the Resort of one complex are different hotels."""
    return {one.kind, other.kind} == {"hotel", "resort"}


def _same_word(one: str, other: str) -> bool:
    """Whether one is a misspelt other. In a short word one letter makes another word."""
    if min(len(one), len(other)) < 5:
        return False
    return SequenceMatcher(None, one, other).ratio() >= _SAME_WORD
