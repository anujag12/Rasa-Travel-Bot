"""Weighted route recommendation (no bot needed, synthetic rows - see actions/results.py:pick_recommended).

    venv/bin/python tests/test_weighted_route_pick.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions.results import pick_recommended  # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


def row(mode, carbon_kg, price_eur=None):
    return {"mode": mode, "carbon_kg": carbon_kg, "price_eur": price_eur}


# Real numbers from a live Berlin -> Rome lookup: train and car have no price source, flight does.
TRAIN, CAR, FLIGHT = row("train", 35.5), row("car", 202.3), row("flight", 151.3, 77)
BUDGET = 1500

check("high: train (lowest carbon) wins over a cheap flight", pick_recommended([TRAIN, CAR, FLIGHT], "high", BUDGET) is TRAIN)
check("high: still lowest-carbon when the flight is free", pick_recommended([TRAIN, CAR, row("flight", 151.3, 1)], "high", BUDGET) is TRAIN)
check("medium: train still wins (carbon lead outweighs the flight's price edge)", pick_recommended([TRAIN, CAR, FLIGHT], "medium", BUDGET) is TRAIN)
check("low: the cheap flight wins over the lower-carbon train", pick_recommended([TRAIN, CAR, FLIGHT], "low", BUDGET) is FLIGHT)
check(
    "low, no price data at all: falls back to lowest carbon (nothing invented)",
    pick_recommended([TRAIN, CAR, row("flight", 400)], "low", None) is TRAIN,
)
check("only one mode available: returned as-is, no blending", pick_recommended([FLIGHT], "low", BUDGET) is FLIGHT)

pricey_flight = row("flight", 130, 1490)
check(
    "low: a flight priced near the whole budget loses to an unverified (neutral) ground option",
    pick_recommended([TRAIN, CAR, pricey_flight], "low", BUDGET) is not pricey_flight,
)

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
