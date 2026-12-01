"""Offline regional street suggestions. Saved customer sites are queried separately."""

import gzip
import json
import re
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "resources/socal"
ALIASES = dict(
    zip(
        "street avenue road drive boulevard lane court highway parkway place terrace circle north south east west plaza trail square way freeway".split(),
        "st ave rd dr blvd ln ct hwy pkwy pl ter cir n s e w plz trl sq way fwy".split(),
    )
)
DIRECTIONS = set("n s e w ne se nw sw".split())


def words(text):
    return " ".join(ALIASES.get(w, w) for w in re.findall(r"[a-z0-9]+", text.lower()))


@lru_cache(maxsize=10)
def shard(char):
    path = DATA / (char + ".json.gz")
    if not path.exists():
        return []
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return [
            (words(street), street, city, zipcode, parity, rank, ranges)
            for street, city, zipcode, parity, rank, ranges in json.load(f)
        ]


def suggest(query):
    found = re.fullmatch(r"\s*(\d{1,7})\s+(.{2,120})", query.strip())
    if not found:
        return []
    number, tail = found.groups()
    street, comma, locality = tail.partition(",")
    locality = words(locality)
    prefix = words(street)
    tokens = prefix.split()
    if not tokens:
        return []
    base = tokens[1:] if tokens[0] in DIRECTIONS else tokens
    if not base or len(base[0]) < 2 and not base[0].isdigit():
        return []
    n = int(number)
    matches = {}
    for key, street, city, zipcode, parity, rank, ranges in shard(base[0][0]):
        if parity == ("E" if n % 2 else "O"):
            continue
        short = (
            key.split(" ", 1)[1] if " " in key and key.split()[0] in DIRECTIONS else key
        )
        variants = (key, short) if tokens[0] not in DIRECTIONS else (key,)
        if (
            comma
            and locality
            and not any(
                x.startswith(locality)
                for x in (
                    words(city) + " ca " + zipcode,
                    words(city) + " " + zipcode,
                    zipcode,
                )
            )
        ):
            continue
        if not any(
            candidate.startswith(prefix)
            for v in variants
            for candidate in (
                v + " " + words(city) + " ca " + zipcode,
                v + " " + zipcode,
                v + " " + words(city) + " " + zipcode,
            )
        ):
            continue
        if not any(lo <= n <= hi for lo, hi in zip(ranges[::2], ranges[1::2])):
            continue
        formatted = ", ".join(
            filter(None, (number + " " + street, city, "CA " + zipcode))
        )
        matches.setdefault(
            formatted,
            (
                rank,
                {
                    "formatted_address": formatted,
                    "city": city,
                    "state": "CA",
                    "zip": zipcode,
                },
            ),
        )
    # Include each matching county before using the remaining slots for one area.
    by_county = {}
    for _, (rank, item) in sorted(matches.items(), key=lambda x: (x[1][0], x[0])):
        by_county.setdefault(rank, []).append(item)
    return [rows[i] for i in range(10) for rows in by_county.values() if len(rows) > i][
        :10
    ]
