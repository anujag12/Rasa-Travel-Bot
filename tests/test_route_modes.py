"""Which modes are offered for which routes (no bot needed; place data is written in by hand).

    venv/bin/python tests/test_route_modes.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions.route_modes import available_modes  # noqa: E402

IN, DE, FR, GB, PT, GR, TR, IS, EG, JP, US, AU, LK, IE = (
    {"country": c, "continent": k}
    for c, k in [("in", "Asia"), ("de", "Europe"), ("fr", "Europe"), ("gb", "Europe"), ("pt", "Europe"),
                 ("gr", "Europe"), ("tr", "Europe"), ("is", "Europe"), ("eg", "Africa"), ("jp", "Asia"),
                 ("us", "North America"), ("au", "Oceania"), ("lk", "Asia"), ("ie", "Europe")]
)
ALL, NO_CAR, FLIGHT = ["train", "car", "flight"], ["train", "flight"], ["flight"]

# (label, origin, origin info, destination, destination info, km, expected modes, expected note fragment)
CASES = [
    ("Delhi -> Berlin: different continents", "Delhi", IN, "Berlin", DE, 5778, FLIGHT, "different continents"),
    ("Cairo -> Berlin: different continents", "Cairo", EG, "Berlin", DE, 2900, FLIGHT, "different continents"),
    ("Berlin -> Paris: all three", "Berlin", DE, "Paris", FR, 877, ALL, ""),
    ("London -> Paris: tunnel and ferry", "London", GB, "Paris", FR, 344, ALL, ""),
    ("Dublin -> London: ferry", "Dublin", IE, "London", GB, 460, ALL, ""),
    ("Reykjavik -> Paris: island, no link", "Reykjavik", IS, "Paris", FR, 2260, FLIGHT, "no train or road link"),
    ("Colombo -> Delhi: island, no link", "Colombo", LK, "Delhi", IN, 2000, FLIGHT, "no train or road link"),
    ("Delhi -> Mumbai: same country", "Delhi", IN, "Mumbai", IN, 1150, ALL, ""),
    ("Tokyo -> Kyoto: inside an island country", "Tokyo", JP, "Kyoto", JP, 370, ALL, ""),
    ("Berlin -> Lisbon: too far to drive", "Berlin", DE, "Lisbon", PT, 2314, NO_CAR, "Car isn't shown"),
    ("Berlin -> Athens: too far to drive", "Berlin", DE, "Athens", GR, 1800, NO_CAR, "Car isn't shown"),
    ("Istanbul -> Berlin: train yes, car no", "Istanbul", TR, "Berlin", DE, 2200, NO_CAR, "Car isn't shown"),
    ("Lisbon -> Copenhagen: too far for both", "Lisbon", PT, "Copenhagen", DE, 2600, FLIGHT, "too far for a train or a car"),
    ("New York -> Los Angeles: too far for both", "New York", US, "Los Angeles", US, 3940, FLIGHT, "too far for a train or a car"),
    ("Sydney -> Perth: too far for both", "Sydney", AU, "Perth", AU, 3300, FLIGHT, "too far for a train or a car"),
    ("place lookup failed, short trip", "A", None, "B", None, 500, ALL, ""),
    ("place lookup failed, medium trip", "A", None, "B", None, 1800, NO_CAR, "Car isn't shown"),
    ("place lookup failed, long trip", "A", None, "B", None, 3000, FLIGHT, "too far for a train or a car"),
]

results = []
for label, o, oi, d, di, km, want_modes, want_note in CASES:
    modes, note = available_modes(o, d, oi, di, km)
    ok = modes == want_modes and want_note in note and (bool(note) == bool(want_note))
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f"  -> got {modes}, {note!r}"))

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
