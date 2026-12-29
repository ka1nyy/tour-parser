"""Breaks a printed hotel name into words that can be compared with another operator's name.

All word lists are here. When two names of one hotel do not meet, this is the place to look first.
"""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

# Added or left out at will.
_FILLERS = {"a", "an", "and", "at", "by", "hotel", "in", "of", "on", "resort", "spa", "the"}
# Shared by many hotels, and still the only difference between some of them.
_COMMON = {
    "al", "apartment", "aquapark", "area", "bay", "beach", "boutique", "casino", "class", "club",
    "collection", "deluxe", "design", "el", "honeymoon", "island", "luxury", "maritim", "side",
    "signature", "tui",
}  # fmt: skip
# Hotels carry the name of their city. Quarters and beaches come from the operators' own labels.
_CITIES = """
    Abu Dhabi, Ajman, Dubai, Fujairah, Palm, Ras Al Khaimah, Sharjah, Yas,
    Alanya, Antalya, Belek, Galata, Istanbul, Kemer, Pera, Topkapi, Yenikapi,
    Bangkok, Hua Hin, Jomtien, Krabi, Pattaya, Phuket, Samui,
    Dahab, Hurghada, Marsa Alam, Sharm,
    Da Nang, Nha Trang, Phu Quoc, Vietnam
"""
_SPELLINGS = {
    "apart": "apartment",
    "aparthotel": "apartment",
    "aprt": "apartment",
    "apt": "apartment",
    "blu": "blue",
    "butik": "boutique",
    "centre": "center",
    "jumeira": "jumeirah",
    "marriot": "marriott",
    "otel": "hotel",
    "oteli": "hotel",
    "residency": "residence",
    "rezidan": "residence",
    "saint": "st",
    "suit": "suite",
}
_PHRASES = {
    "((standard|deluxe) )?(apartment|aprt|apt)( deluxe)?$": "apartment",
    "(aqua|water) ?park": "aquapark",
    "jbr": "jumeirah beach residence",
    "jlt": "jumeirah lakes towers",
    "jvc": "jumeirah village circle",
    "palm jumeirah": "palm",
    "pickalbatros": "albatros",
    "sharm el sh(ei|ie)kh": "sharm",
    "viet nam": "vietnam",
}
# Soft brands and owners: one operator prints them after the name, another does not.
_BRANDS = "|".join(
    (
        "(an? )?(all inclusive|ascend|autograph|curio|handwritten|luxury|tapestry|trademark"
        "|vignette) collection( hotel| resort)?",
        "(an? |the )?tribute portfolio( hotel)?",
        "mgallery( collection)?",
        "an ihg hotel",
        "by (accor|compass hospitality|gewan|hilton|hyatt|ihg|marriott|recall hotels|rotana"
        "|sofitel|thaiwat|wyndham)",
        "(an? )?(member of|(concept|managed|operated|powered) by) .*",
    )
)

_FORMER = re.compile(r"\(\s*(?:ex|former(?:ly)?)\b([^()]*)\)?|\bex\.([^()]+)$", re.IGNORECASE)
_ADULTS_ONLY = re.compile(r"\badults?\s+only\b|\b1[2-8]\s*\+|\+\s*1[2-8]\b", re.IGNORECASE)

type Words = tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Name:
    """What a printed name says.

    `traits` tell two hotels of one chain apart when the rest of their names is the same.
    `kind` is "hotel", "resort" or nothing.
    """

    words: Words
    former: tuple[Words, ...]
    traits: frozenset[str]
    kind: str

    @property
    def all(self) -> tuple[Words, ...]:
        return tuple(filter(None, (self.words, *self.former)))


class NameReader:
    """Reads the names of one country. The operators' own labels tell which words are places."""

    def __init__(self, labels: Iterable[str]) -> None:
        parts = [part for label in (_CITIES, *labels) for part in re.split(r" - |[(),]", label)]
        places = {place for part in parts if re.fullmatch("[a-z ]{3,}", place := _plain(part))}
        places -= _COMMON | _FILLERS
        # A space may be missing: "Khaolak" is "Khao Lak".
        longest_first = sorted(places, key=lambda place: (-len(place), place))
        self._place = re.compile(rf"\b({'|'.join(longest_first).replace(' ', ' ?')})\b")
        self._places = frozenset(_spelling(place.replace(" ", "")) for place in places)

    def is_telling(self, word: str) -> bool:
        return word not in _FILLERS and word not in _COMMON and word not in self._places

    def read(self, text: str) -> Name:
        former = ["".join(names) for names in _FORMER.findall(text)]
        text = _FORMER.sub(" ", text)
        words = self._words(_ADULTS_ONLY.sub(" ", text))
        traits = {word for word in words if word == "apartment" or word.isdigit()}
        if _ADULTS_ONLY.search(text):
            traits.add("adults only")
        kinds = re.findall("hotel|resort", text.casefold())
        return Name(
            words=words,
            former=tuple(map(self._words, former)),
            traits=frozenset(traits),
            kind=kinds[-1] if kinds else "",
        )

    def _words(self, text: str) -> Words:
        text = _plain(text)
        for phrase, short in _PHRASES.items():
            text = re.sub(rf"\b{phrase}\b", short, text)
        text = self._place.sub(lambda place: place[0].replace(" ", ""), text)
        words = _split(re.sub(rf"\b({_BRANDS})\b", " ", text))
        if not any(map(self.is_telling, words)):
            words = _split(text)
        return tuple(word for word in words if word not in _FILLERS) or words


def same_words(one: str, other: str) -> bool:
    """Whether two printed names differ only in case, order and words added at will."""
    return set(_split(_plain(one))) - _FILLERS == set(_split(_plain(other))) - _FILLERS


def _plain(text: str) -> str:
    """Small letters and digits without accents, with single spaces between the words."""
    text = unicodedata.normalize("NFKD", text.casefold().replace("ı", "i").replace("đ", "d"))
    text = "".join(letter for letter in text if not unicodedata.combining(letter))
    return " ".join(re.findall(r"[^\W_]+", re.sub(r"['’](?=s\b)", "", text)))


def _split(text: str) -> Words:
    return tuple(dict.fromkeys(_spelling(word) for word in text.split()))


def _spelling(word: str) -> str:
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    return _SPELLINGS.get(word, word)
