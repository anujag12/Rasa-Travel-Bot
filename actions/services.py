"""Outside services (geocoding, carbon, flights, activities) and the distance maths.

Every call is wrapped so a network problem or a missing key returns None and the
caller falls back to an estimate instead of crashing.
"""

import math
import os
import threading
import time
from functools import wraps
from typing import Any, Dict, Text

import requests

from .city_facts import city_facts, is_country
from .config import (
    CITY_IATA_CODES,
    CLIMATIQ_API_KEY,
    OPENCAGE_API_KEY,
    OPENTRIPMAP_API_KEY,
    TRAVELPAYOUTS_API_KEY,
)


def ttl_cache(seconds: int):
    """Small in-memory cache for API lookups.

    It keeps repeat destinations fast when many users plan at once, and it saves
    the small free quotas (Climatiq: 500 calls a month). Failures are never
    cached, so a short outage does not stick.
    """

    def decorator(func):
        store = {}
        lock = threading.Lock()

        @wraps(func)
        def wrapper(*args):
            key = args
            now = time.monotonic()
            with lock:
                hit = store.get(key)
                if hit and now - hit[0] < seconds:
                    return hit[1]
            result = func(*args)
            failed = result is None or (isinstance(result, tuple) and result and result[0] == "not_found")
            if not failed:
                with lock:
                    store[key] = (now, result)
            return result

        wrapper.cache_clear = lambda: store.clear()
        return wrapper

    return decorator


@ttl_cache(24 * 3600)
def geocode_city(city_name: Text):
    """City name -> (latitude, longitude) from our own list, else via OpenCage, or None if the key or call fails."""
    known = city_facts(city_name)
    if known:
        return known["coords"]
    if not OPENCAGE_API_KEY:
        return None
    try:
        response = requests.get(
            "https://api.opencagedata.com/geocode/v1/json",
            params={"q": city_name, "key": OPENCAGE_API_KEY, "limit": 1},
            timeout=5,
        )
        response.raise_for_status()
        results = response.json().get("results")
        if results:
            geometry = results[0]["geometry"]
            return geometry["lat"], geometry["lng"]
    except (requests.RequestException, KeyError, ValueError):
        return None
    return None


@ttl_cache(24 * 3600)
def place_info(city_name: Text):
    """{"country": "de", "continent": "Europe"} for a place from our own list, else via OpenCage, or None if unknown."""
    known = city_facts(city_name)
    if known and known["continent"]:
        return {"country": known["country"], "continent": known["continent"]}
    if not OPENCAGE_API_KEY:
        return None
    try:
        response = requests.get(
            "https://api.opencagedata.com/geocode/v1/json",
            params={"q": city_name, "key": OPENCAGE_API_KEY, "limit": 1, "no_annotations": 1},
            timeout=5,
        )
        response.raise_for_status()
        results = response.json().get("results")
        if results:
            parts = results[0]["components"]
            if parts.get("country_code"):
                return {"country": parts["country_code"].lower(), "continent": parts.get("continent")}
    except (requests.RequestException, KeyError, ValueError):
        return None
    return None


# OpenCage files these big cities as a "state", like Texas or Bavaria, with nothing to tell them apart. A short
# explicit list is safer than a guess: accepting a real state like California as a city would be worse.
STATE_LEVEL_CITY_NAMES = {"tokyo", "mexico city", "delhi"}


@ttl_cache(24 * 3600)
def classify_place(name: Text):
    """Decide (our own city and country lists first, then OpenCage) whether a typed place is a city, a region or not found.

    Cities outside our curated list still work for distance and activities. A
    country or other broad region is too big for a single-destination trip (the
    original "India" bug). Returns (kind, value): kind is "city", "region" or
    "not_found"; for a city, value is (lat, lng, clean_display_name).
    """
    known = city_facts(name)
    if known:
        return ("city", (*known["coords"], known["name"]))
    if is_country(name):
        return ("region", None)
    if not OPENCAGE_API_KEY or not name or not name.strip():
        return ("not_found", None)
    try:
        response = requests.get(
            "https://api.opencagedata.com/geocode/v1/json",
            params={"q": name.strip(), "key": OPENCAGE_API_KEY, "limit": 1, "no_annotations": 1},
            timeout=6,
        )
        response.raise_for_status()
        results = response.json().get("results") or []
        if not results:
            return ("not_found", None)

        result = results[0]
        components = result.get("components", {})
        place_type = (components.get("_type") or "").lower()
        city_name = (
            components.get("city")
            or components.get("town")
            or components.get("village")
            or components.get("municipality")
        )
        if not city_name and place_type == "state" and (components.get("state") or "").lower() in STATE_LEVEL_CITY_NAMES:
            city_name = components["state"]

        if not city_name and place_type in ("country", "state", "continent", "region", "province"):
            return ("region", None)
        if not city_name:
            # No settlement at all (an ocean, a mountain range): too vague for a destination.
            return ("region", None)

        geometry = result.get("geometry", {})
        lat, lng = geometry.get("lat"), geometry.get("lng")
        if lat is None or lng is None:
            return ("not_found", None)
        return ("city", (lat, lng, city_name))
    except (requests.RequestException, KeyError, ValueError):
        return ("not_found", None)


# Central London, matching the fixed flight origin (LON).
ORIGIN_COORDS = (51.5074, -0.1278)


def haversine_km(coord1, coord2) -> float:
    """Straight-line distance in km between two (lat, lon) points.

    Real routes are longer, but this works for any city and not only our table.
    """
    lat1, lon1 = coord1
    lat2, lon2 = coord2
    earth_radius_km = 6371
    d_lat = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lon / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return earth_radius_km * c


def estimate_distance_km(origin: Text, destination: Text, eco_data: Dict[str, Any]) -> float:
    """Distance between two cities: geocoded if possible, else our table, else an average."""
    origin_location = geocode_city(origin)
    destination_location = geocode_city(destination)

    if origin_location is not None and destination_location is not None:
        return round(haversine_km(origin_location, destination_location))
    if destination_location is not None:
        return round(haversine_km(ORIGIN_COORDS, destination_location))

    distances = eco_data["default_city_distances_km"]
    key = destination.strip().lower()
    return distances.get(key, 900)  # 900 km: a fair European average


# Free-tier Climatiq emission factors. The travel/distance endpoint is premium
# only, and car has no free factor, so car always uses the offline formula.
CLIMATIQ_ACTIVITY_IDS = {
    "train": "passenger_train-route_type_na-fuel_source_na",
    "flight_short_haul": (
        "passenger_flight-route_type_international-aircraft_type_na-"
        "distance_short_haul_lt_3700km-class_na-rf_included-distance_uplift_included"
    ),
    "flight_long_haul": (
        "passenger_flight-route_type_international-aircraft_type_na-"
        "distance_long_haul_gt_3700km-class_na-rf_included-distance_uplift_included"
    ),
}


@ttl_cache(24 * 3600)
def calculate_carbon_with_climatiq(distance_km: float, transport_mode: Text):
    """CO2e in kg from Climatiq, or None on any failure or unsupported mode (never invented)."""
    if not CLIMATIQ_API_KEY:
        return None

    if transport_mode == "train":
        activity_id = CLIMATIQ_ACTIVITY_IDS["train"]
    elif transport_mode == "flight":
        activity_id = (
            CLIMATIQ_ACTIVITY_IDS["flight_long_haul"]
            if distance_km >= 3700
            else CLIMATIQ_ACTIVITY_IDS["flight_short_haul"]
        )
    else:
        return None

    try:
        response = requests.post(
            "https://api.climatiq.io/data/v1/estimate",
            headers={"Authorization": f"Bearer {CLIMATIQ_API_KEY}"},
            json={
                "emission_factor": {"activity_id": activity_id, "data_version": "^0"},
                "parameters": {"distance": distance_km, "distance_unit": "km"},
            },
            timeout=8,
        )
        response.raise_for_status()
        return response.json().get("co2e")
    except (requests.RequestException, KeyError, ValueError):
        return None


def calculate_carbon_offline(distance_km: float, transport_mode: Text, eco_data: Dict[str, Any]) -> float:
    """Fallback formula: distance (km) x emission factor (kg CO2 per km) from data/eco_data.json."""
    factors = {t["mode"]: t["typical_emission_factor_kg_per_km"] for t in eco_data["transport_options"]}
    factor = factors.get(transport_mode, factors["train"])
    return round(distance_km * factor, 1)


@ttl_cache(15 * 60)
def search_flights(origin: Text, destination: Text):
    """Cheapest recent flights from the Travelpayouts API.

    Returns None if the key is missing, a city has no IATA code, or the call fails.
    Callers must never invent flight prices.
    """
    if not TRAVELPAYOUTS_API_KEY:
        return None

    # No default to London's code for an unknown origin: a plausible but wrong
    # answer is worse than none.
    origin_code = CITY_IATA_CODES.get(origin.strip().lower())
    destination_code = CITY_IATA_CODES.get(destination.strip().lower())
    if not origin_code or not destination_code:
        return None

    try:
        response = requests.get(
            "https://api.travelpayouts.com/v1/prices/cheap",
            params={
                "origin": origin_code,
                "destination": destination_code,
                "currency": "eur",
                "token": TRAVELPAYOUTS_API_KEY,
            },
            timeout=8,
        )
        response.raise_for_status()
        payload = response.json()
        if not payload.get("success"):
            return None

        offers = payload.get("data", {}).get(destination_code, {})
        flights = []
        for stops_key, offer in offers.items():
            flights.append(
                {
                    "price_eur": offer.get("price"),
                    "airline": offer.get("airline", "Unknown"),
                    "duration_hours": None,  # not provided by this endpoint
                    "departure_date": (offer.get("departure_at") or "")[:10],
                }
            )
        flights.sort(key=lambda f: f["price_eur"] or float("inf"))
        return flights[:3] or None
    except (requests.RequestException, KeyError, ValueError, AttributeError):
        return None


@ttl_cache(6 * 3600)
def search_activities(destination: Text):
    """Cultural, low-impact places near the destination from OpenTripMap.

    Returns None if the key is missing, the city cannot be geocoded or the call fails.
    """
    if not OPENTRIPMAP_API_KEY:
        return None

    location = geocode_city(destination)
    if location is None:
        return None
    lat, lon = location

    try:
        response = requests.get(
            "https://api.opentripmap.com/0.1/en/places/radius",
            params={
                "apikey": OPENTRIPMAP_API_KEY,
                "radius": 5000,
                "lon": lon,
                "lat": lat,
                "kinds": "cultural,museums,historic",
                # Ask for more than the 3 we show: results repeat landmarks and include very short names, so we need room to filter.
                "limit": 12,
                "format": "json",
            },
            timeout=8,
        )
        response.raise_for_status()
        places = response.json()
        seen_names = set()
        results = []
        for p in places:
            name = (p.get("name") or "").strip()
            key = name.lower()
            if not name or len(name) < 4 or key in seen_names:
                continue
            seen_names.add(key)
            results.append({"name": name, "kind": (p.get("kinds") or "").split(",")[0]})
            if len(results) == 3:
                break
        return results
    except (requests.RequestException, KeyError, ValueError):
        return None


# The free public Overpass servers are often slow or overloaded, so several are tried in turn.
# OVERPASS_URL replaces the list with one server (used to test the fallback).
OVERPASS_URLS = (
    [os.environ["OVERPASS_URL"]]
    if os.environ.get("OVERPASS_URL")
    else [
        "https://overpass.openstreetmap.fr/api/interpreter",
        "https://lz4.overpass-api.de/api/interpreter",
        "https://overpass-api.de/api/interpreter",
    ]
)
OVERPASS_BUDGET_SECONDS = 5
_live_paused_until = 0.0


@ttl_cache(24 * 3600)
def search_public_transport(city_name: Text):
    """Count public transport stops within 1 km of the city centre (OpenStreetMap, via Overpass).

    Returns {"rail", "metro", "tram", "bus"}: the number of distinct stops of each kind, or None if the
    city cannot be located or no server answers within 5 seconds. After a total failure, live lookups
    pause for 2 minutes so answers stay quick. The counts are a rough sign of how well a centre is served,
    not a timetable. Overpass refuses requests without a User-Agent.
    """
    global _live_paused_until
    if time.monotonic() < _live_paused_until:
        return None
    location = geocode_city(city_name)
    if location is None:
        return None
    lat, lon = location
    query = (
        "[out:json][timeout:4];("
        f'node(around:1000,{lat},{lon})["railway"~"^(station|halt|tram_stop)$"];'
        f'node(around:1000,{lat},{lon})["highway"="bus_stop"];'
        ");out tags;"
    )
    deadline = time.monotonic() + OVERPASS_BUDGET_SECONDS
    for url in OVERPASS_URLS:
        remaining = deadline - time.monotonic()
        if remaining < 0.5:
            break
        try:
            response = requests.post(
                url,
                data={"data": query},
                headers={"User-Agent": "GoEcoTravelAdvisor/1.0 (student project)"},
                timeout=min(3.5, remaining),
            )
            response.raise_for_status()
            stops = {"rail": set(), "metro": set(), "tram": set(), "bus": set()}
            for element in response.json()["elements"]:
                tags = element.get("tags", {})
                if tags.get("highway") == "bus_stop":
                    kind = "bus"
                elif tags.get("railway") == "tram_stop":
                    kind = "tram"
                elif tags.get("station") == "subway":
                    kind = "metro"
                else:
                    kind = "rail"
                stops[kind].add(tags.get("name") or element["id"])  # one stop = one name
            return {kind: len(names) for kind, names in stops.items()}
        except (requests.RequestException, KeyError, ValueError):
            continue
    _live_paused_until = time.monotonic() + 120
    return None
