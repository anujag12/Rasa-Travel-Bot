"""Public transport card when the live service is unavailable (no bot needed, but OpenCage is used to locate cities).

    venv/bin/python tests/test_transport_fallback.py
"""
import os
import sys
import time
from pathlib import Path

os.environ["OVERPASS_URL"] = "http://127.0.0.1:9/none"   # nothing listens here: every live lookup fails
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions.local_transport import build_transit_card, transit_text, transport_level  # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


start = time.time()
paris = build_transit_card("Paris")
check("live service down: card still has the curated overview", paris["counts"] is None and "Métro" in paris["systems"])
check("the text says live data is missing, not invented", "couldn't get live stop data" in transit_text(paris))

start = time.time()
munich = build_transit_card("Munich")
check("city outside our data: honest note, no made-up systems", munich["counts"] is None and munich["systems"] is None)
check("after a failure the next answer is instant (live lookups pause)", time.time() - start < 1.5, f"{time.time() - start:.1f}s")

check("level: big centre is excellent", transport_level({"rail": 2, "metro": 15, "tram": 0, "bus": 62}) == "excellent")
check("level: some rail plus buses is good", transport_level({"rail": 2, "metro": 0, "tram": 0, "bus": 15}) == "good")
check("level: buses only is limited", transport_level({"rail": 0, "metro": 0, "tram": 0, "bus": 40}) == "limited")
check("level: hardly any stops is limited", transport_level({"rail": 0, "metro": 0, "tram": 0, "bus": 3}) == "limited")

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
