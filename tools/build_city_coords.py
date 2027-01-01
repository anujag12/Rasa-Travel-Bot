"""Rebuild frontend/city_coords.json: coordinates for the cities the GPS button can name.

Uses OpenCage (about one request per second, ~160 requests). Run it only if data/country_cities.json changes:
    venv/bin/python tools/build_city_coords.py
"""
import json
import os
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
KEY = os.environ["OPENCAGE_API_KEY"]

SUPPORTED = ["London", "Paris", "Berlin", "Amsterdam", "Rome", "Barcelona", "Lisbon", "Vienna", "Copenhagen"]
countries = json.load(open(ROOT / "data" / "country_cities.json"))["countries"]
names = list(dict.fromkeys(SUPPORTED + [city for cities in countries.values() for city in cities]))

rows = []
for name in names:
    for _ in range(3):
        try:
            response = requests.get(
                "https://api.opencagedata.com/geocode/v1/json",
                params={"q": name, "key": KEY, "limit": 1, "no_annotations": 1},
                timeout=15,
            )
            response.raise_for_status()
            results = response.json()["results"]
            if results:
                geometry, parts = results[0]["geometry"], results[0]["components"]
                rows.append([name, round(geometry["lat"], 4), round(geometry["lng"], 4), parts.get("country_code", "").upper()])
            break
        except requests.RequestException:
            time.sleep(3)
    time.sleep(1.1)

(ROOT / "frontend" / "city_coords.json").write_text(json.dumps(rows, ensure_ascii=False, separators=(",", ":")))
print(f"wrote {len(rows)} cities")
