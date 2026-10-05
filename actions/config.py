"""Settings, city lists and small helpers shared by the other action modules."""

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Text

from dotenv import load_dotenv
from rasa_sdk import Tracker

load_dotenv()

CLIMATIQ_API_KEY = os.getenv("CLIMATIQ_API_KEY")
OPENCAGE_API_KEY = os.getenv("OPENCAGE_API_KEY")
OPENTRIPMAP_API_KEY = os.getenv("OPENTRIPMAP_API_KEY")
TRAVELPAYOUTS_API_KEY = os.getenv("TRAVELPAYOUTS_API_KEY")

# Flight search uses the free Travelpayouts API (Amadeus needs a paid key and Kiwi
# closed public signups in 2024). It needs IATA city codes, hence this small table.
CITY_IATA_CODES = {
    "london": "LON",
    "amsterdam": "AMS",
    "lisbon": "LIS",
    "vienna": "VIE",
    "copenhagen": "CPH",
    "rome": "ROM",
    "berlin": "BER",
    "paris": "PAR",
    "barcelona": "BCN",
}

CITY_FLAGS = {
    "london": "🇬🇧",
    "amsterdam": "🇳🇱",
    "lisbon": "🇵🇹",
    "vienna": "🇦🇹",
    "copenhagen": "🇩🇰",
    "rome": "🇮🇹",
    "berlin": "🇩🇪",
    "paris": "🇫🇷",
    "barcelona": "🇪🇸",
}

# The bot only plans trips to cities we have hotel, flight and demo data for; buttons work better than free input.
SUPPORTED_DESTINATION_CITIES = ["Amsterdam", "Lisbon", "Vienna", "Copenhagen", "Rome", "Berlin", "Paris", "Barcelona"]
SUPPORTED_ORIGIN_CITIES = ["London", "Paris", "Berlin", "Amsterdam", "Rome", "Barcelona"]


def city_buttons(cities: List[Text]) -> List[Dict[str, Text]]:
    """Quick-reply buttons for a list of cities, with flag emoji."""
    return [{"title": f"{CITY_FLAGS.get(c.lower(), '')} {c}".strip(), "payload": c} for c in cities]


# Added to every city button list, so a user whose city is not supported still has a way forward.
OTHER_CITY_BUTTON = {"title": "My city isn't listed", "payload": "/request_human_advisor"}
# Only added to ORIGIN buttons. The payload never reaches Rasa - the frontend catches it and asks
# the browser for the location itself (see frontend/app.js).
LOCATE_BUTTON = {"title": "📍 Use my location", "payload": "__use_my_location__"}
PLAN_TRIP_BUTTONS = [{"title": "Plan a trip", "payload": "/plan_trip"}]
DATE_QUICK_REPLIES = [
    {"title": "This weekend", "payload": "This weekend"},
    {"title": "In 2 weeks", "payload": "In 2 weeks"},
    {"title": "Next month", "payload": "Next month"},
    {"title": "Flexible / not sure yet", "payload": "Flexible dates"},
]


# "What matters most?" answers. The payloads skip NLU. The level (high / medium / low) weights the hotel ranking.
PRIORITY_BUTTONS = [
    {"title": "Lowest carbon", "payload": '/provide_sustainability_preference{"sustainability_level": "high"}'},
    {"title": "Balance carbon and price", "payload": '/provide_sustainability_preference{"sustainability_level": "medium"}'},
    {"title": "Best price", "payload": '/provide_sustainability_preference{"sustainability_level": "low"}'},
]


# Route limits (see route_modes.py): beyond these distances a train or a car is not shown as an option.
TRAIN_MAX_KM = 2500
CAR_MAX_KM = 1500

# Countries (ISO codes) with no train or road link to other countries. Trips inside one of them keep
# every mode. The UK and Ireland are not listed: the Channel Tunnel and ferries connect them.
ISLAND_COUNTRIES = {"is", "mt", "cy", "jp", "lk", "ph", "id", "tw", "cu", "jm", "do", "ht", "bs", "nz", "au", "mg"}

# Country and continent of our curated cities, so they need no lookup.
CURATED_PLACES = {
    "london": ("gb", "Europe"), "paris": ("fr", "Europe"), "berlin": ("de", "Europe"),
    "amsterdam": ("nl", "Europe"), "rome": ("it", "Europe"), "barcelona": ("es", "Europe"),
    "lisbon": ("pt", "Europe"), "vienna": ("at", "Europe"), "copenhagen": ("dk", "Europe"),
}

# A trip may have at most this many destinations (the first one plus extra stops). Bigger itineraries go to a human.
MAX_DESTINATIONS = 3


def same_city_text(city: Text) -> Text:
    return f"{city} to {city} isn't a trip - which two cities do you mean?"


# "No budget limit" is a large finite number, not infinity, because JSON has no Infinity. Every hotel still
# passes the budget filter. format_budget() turns it back into text.
UNLIMITED_BUDGET = 100000.0
BUDGET_ANY_PHRASES = ("any", "no limit", "no budget limit", "unlimited", "doesn't matter", "flexible budget")


def format_budget(budget) -> Text:
    """Show the budget as '€N' or 'no strict limit'."""
    if budget is None:
        return "no set budget"
    if budget >= UNLIMITED_BUDGET:
        return "no strict limit"
    return f"€{budget:.0f}"


DATA_FILE = Path(__file__).resolve().parent.parent / "data" / "eco_data.json"


def load_eco_data() -> Dict[str, Any]:
    """Read the demo dataset of hotels, transport and distances."""
    with open(DATA_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def trip_stops(tracker: Tracker) -> List[Text]:
    """Ordered stops of the current trip: origin, first destination, then any extra stops.

    Longer than 2 only for a real multi-city trip.
    """
    stops = [tracker.get_slot("origin"), tracker.get_slot("destination")]
    stops += tracker.get_slot("extra_destinations") or []
    return [s for s in stops if s]


# Typed answers that are not real answers to a trip question (see form_answer_guard).
RESET_REQUEST = re.compile(
    r"^\s*(please\s+)?(reset|restart|start\s+(over|fresh|afresh|again)|begin\s+again|clear(\s+(it|all|everything|chat))?|new\s+(trip|chat|conversation))\s*[.!]*\s*$",
    re.IGNORECASE,
)
HELP_WORDS = {
    "help", "what", "huh", "idk", "i dont know", "i don't know", "dunno", "not sure", "unsure",
    "back", "go back", "undo", "previous", "hmm", "um", "?", "??",
}
BARE_AFFIRMATIONS = {"yes", "yeah", "yep", "yup", "ok", "okay", "sure", "y", "ok yes", "yes please", "alright", "fine"}
