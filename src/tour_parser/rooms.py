"""What a room description says about the kind of room and the money back.

"SUPERIOR ROOM" at one operator is "Standard twin [StdTwin]" at another, so only words that name
a class are read, and a description without one says nothing.
"""

import re

# The first match wins: a deluxe suite is a suite, and a deluxe room without a window has none.
_CLASSES = (
    ("без окна", r"basement|(no|without) window|windowless"),
    ("вилла", r"villas?|bungalows?|chalets?|cottages?"),
    ("студия", r"studios?"),
    (
        "сьют",
        r"suites?|apartments?|apts?|duplex|penthouse|residence|loft|\d ?(bed ?rooms?|bdr|br)|"
        r"(one|two|three) bed ?rooms?",
    ),
    ("эконом", r"eco|econ|economy|economic|budget"),
    ("представительский", r"club|executive|exec"),
    ("делюкс", r"deluxe|delux|dlx|del|premium|premier"),
    ("супериор", r"superior|sup"),
    ("стандарт", r"standard|standart|std|classic|guest|run of (the )?house|roh"),
)
_NON_REFUNDABLE = re.compile(r"\bnon?[- ]?ref|\bnrf\b|no refund", re.IGNORECASE)
_CODE = re.compile(r"\[.*?\]")


def room_class(text: str) -> str | None:
    text = _CODE.sub(" ", text)
    for name, words in _CLASSES:
        if re.search(rf"\b({words})\b", text, re.IGNORECASE):
            return name
    return None


def non_refundable(text: str) -> bool:
    return bool(_NON_REFUNDABLE.search(text))
