"""Unit tests for the offline city data, route reading and month names. No bot or API key needed.
Run: python tests/test_city_facts.py"""
import os
import sys
from pathlib import Path

for key in ("OPENCAGE_API_KEY", "CLIMATIQ_API_KEY", "TRAVELPAYOUTS_API_KEY"):
    os.environ[key] = ""
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions.city_facts import cities_in_text, route_in_text  # noqa: E402
from actions.config import load_eco_data  # noqa: E402
from actions.local_transport import TRANSPORT_CUES  # noqa: E402
from actions.services import classify_place, estimate_distance_km, place_info  # noqa: E402
from nlu_components.spell_correction import is_valid_english  # noqa: E402

eco = load_eco_data()
km = lambda a, b: estimate_distance_km(a, b, eco)
CASES = [
    ("Rome to Vienna is measured from Rome, not London", 700 < km("Rome", "Vienna") < 830),
    ("London to Vienna is much further", 1150 < km("London", "Vienna") < 1300),
    ("distance is the same both ways", km("Paris", "Berlin") == km("Berlin", "Paris")),
    ("a known city needs no key", classify_place("kyoto")[0] == "city" and classify_place("kyoto")[1][2] == "Kyoto"),
    ("a country is a region", classify_place("Kazakhstan") == ("region", None)),
    ("nonsense is still not found", classify_place("Blorfville") == ("not_found", None)),
    ("Delhi is in Asia", place_info("Delhi") == {"country": "in", "continent": "Asia"}),
    ("X to Y", route_in_text("how much co2 is London to Rome") == ("London", "Rome")),
    ("Y from X", route_in_text("emissions for Oslo from Munich please") == ("Munich", "Oslo")),
    ("one city is the destination", route_in_text("is flying to Lisbon bad") == (None, "Lisbon")),
    ("one departure city", route_in_text("leaving from Berlin, how much carbon") == ("Berlin", None)),
    ("'nice' is a word, 'Nice' is a city", cities_in_text("a nice trip to Nice") == ["Nice"]),
    ("no city inside another word", cities_in_text("romesh and parish") == []),
    ("november is a real word", is_valid_english("november") and is_valid_english("November")),
    ("'without a car' is a transport question", bool(TRANSPORT_CUES.search("can I see Rome without a car"))),
]
for name, ok in CASES:
    print("PASS " if ok else "FAIL ", name)
print(f"\n{sum(ok for _, ok in CASES)}/{len(CASES)} passed")
sys.exit(0 if all(ok for _, ok in CASES) else 1)
