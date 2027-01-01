"""Offline facts about well-known cities: coordinates, country and continent.

The coordinates come from frontend/city_coords.json (built with OpenCage by tools/build_city_coords.py).
Using them first means these cities work without an API key, and every distance starts at the real origin.
"""

import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Text, Tuple

_ROOT = Path(__file__).resolve().parent.parent

_COUNTRIES_BY_CONTINENT = {
    "Europe": "gb fr de nl it es pt at dk be ch se no fi pl cz hu gr ro bg hr rs si sk lt lv ee is ie ua ru mc va",
    "Asia": "tr jp cn kr th my id vn in ae sg",
    "Africa": "eg ma za ke ng rw",
    "Oceania": "au nz",
    "North America": "us ca mx",
    "South America": "br ar cl pe co",
}
_CONTINENT_OF = {code: name for name, codes in _COUNTRIES_BY_CONTINENT.items() for code in codes.split()}

# These city names are also ordinary English words, so they only count when written with a capital.
_ALSO_WORDS = {"nice", "split", "cork", "bath", "essen", "florence"}


def _load_cities() -> Dict[Text, Dict]:
    rows = json.loads((_ROOT / "frontend" / "city_coords.json").read_text(encoding="utf-8"))
    return {
        name.lower(): {"name": name, "coords": (lat, lng), "country": code.lower(), "continent": _CONTINENT_OF.get(code.lower())}
        for name, lat, lng, code in rows
    }


CITIES = _load_cities()
COUNTRY_NAMES = {n.lower() for n in json.loads((_ROOT / "data" / "country_names.json").read_text(encoding="utf-8"))}
_CITY_PATTERN = re.compile(r"\b(" + "|".join(re.escape(n) for n in sorted(CITIES, key=len, reverse=True)) + r")\b", re.IGNORECASE)


def city_facts(name: Text) -> Optional[Dict]:
    return CITIES.get((name or "").strip().lower())


def is_country(name: Text) -> bool:
    return (name or "").strip().lower() in COUNTRY_NAMES


def cities_in_text(text: Text) -> List[Text]:
    """Known cities in the order they were written, each one once."""
    found: List[Text] = []
    for match in _CITY_PATTERN.finditer(text or ""):
        word = match.group(0)
        if word.lower() in _ALSO_WORDS and not word[:1].isupper():
            continue
        name = CITIES[word.lower()]["name"]
        if name not in found:
            found.append(name)
    return found


def route_in_text(text: Text) -> Tuple[Optional[Text], Optional[Text]]:
    """(origin, destination) in a question such as "co2 for Oslo from Munich". One lone city is the destination."""
    cities = cities_in_text(text)

    def leaves_from(city: Text) -> bool:
        return bool(re.search(rf"\b(?:from|leaving|leave|starting in|based in|live in|i'?m in)\s+{re.escape(city)}\b", text, re.IGNORECASE))

    if not cities:
        return None, None
    if len(cities) == 1:
        return (cities[0], None) if leaves_from(cities[0]) else (None, cities[0])
    first, second = cities[:2]
    return (second, first) if leaves_from(second) and not leaves_from(first) else (first, second)
