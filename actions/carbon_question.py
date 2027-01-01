"""Answer "how much CO2 is Berlin to Paris?" straight away, without planning a whole trip.

If a city is missing, the bot asks for it and keeps what it knows in the slot `carbon_question`:
"?" (nothing yet), "to:Vienna" or "from:Berlin". Only the next two messages can answer it.
"""

import re
from typing import Any, Dict, List, Optional, Text

from rasa_sdk import Tracker
from rasa_sdk.events import SlotSet
from rasa_sdk.executor import CollectingDispatcher

from .city_facts import cities_in_text, route_in_text
from .config import PLAN_TRIP_BUTTONS, SUPPORTED_DESTINATION_CITIES, SUPPORTED_ORIGIN_CITIES, load_eco_data
from .places import extract_extra_trip_facts

CARBON_CUES = re.compile(
    r"\bco2e?\b|carbon|emission|footprint|pollut|climate|planet|environment|\beco\b|eco-|green|clean|dirty|sustainab|\bkilos?\b|\bkg\b",
    re.IGNORECASE,
)
# "green" or "eco" alone can describe a city ("is Berlin green?"), so one city also needs a word about travelling.
_FIRM_CUES = re.compile(r"\bco2e?\b|carbon|emission|emit|footprint|pollut|climate|planet|\bkilos?\b|\bkg\b", re.IGNORECASE)
_TRAVEL_WORDS = re.compile(r"\b(train|plane|flight|fly|flying|car|drive|driving|travel\w*|trip|journey|route|going|go|getting|get|from|to)\b", re.IGNORECASE)
MODE_NAMES = {"train": "train", "car": "car", "flight": "flight"}


def is_carbon_question(tracker: Tracker) -> bool:
    """A real carbon question. Dates or a budget mean the user is describing a trip instead."""
    latest = tracker.latest_message
    text = latest.get("text") or ""
    if (latest.get("intent") or {}).get("name") != "ask_carbon_footprint" or text.startswith("/") or not CARBON_CUES.search(text):
        return False
    if len(cities_in_text(text)) == 1 and not _FIRM_CUES.search(text) and not _TRAVEL_WORDS.search(text):
        return False
    facts = extract_extra_trip_facts(text, exclude_slot="")
    return "budget" not in facts and "travel_dates" not in facts


def show_carbon(dispatcher: CollectingDispatcher, origin: Text, destination: Text) -> List[Dict[Text, Any]]:
    from .results import build_route_options, send_route_card  # here, not at the top: results imports this module

    if origin == destination:
        dispatcher.utter_message(text=f"That's {origin} twice. Which two cities should I compare?")
        return [SlotSet("carbon_question", "?")]
    options = build_route_options(origin, destination, None, load_eco_data(), "high")
    figures = ", ".join(f"{MODE_NAMES[r['mode']]} {r['carbon_kg']} kg" for r in options["rows"])
    text = f"CO2e per person, one way, {origin} → {destination}: {figures}. These are estimates."
    if options["unavailable_note"]:
        text += " " + options["unavailable_note"]
    can_plan = origin in SUPPORTED_ORIGIN_CITIES and destination in SUPPORTED_DESTINATION_CITIES
    buttons = [{"title": "Plan this trip", "payload": f"I want to travel from {origin} to {destination}"}] if can_plan else PLAN_TRIP_BUTTONS
    send_route_card(dispatcher, text, origin, destination, options, buttons)
    return [SlotSet("carbon_question", None)]


def _show_or_ask(dispatcher: CollectingDispatcher, origin: Optional[Text], destination: Optional[Text]) -> List[Dict[Text, Any]]:
    if origin and destination:
        return show_carbon(dispatcher, origin, destination)
    if destination:
        dispatcher.utter_message(text=f"I can compare that straight away. Which city would you leave from to get to {destination}?")
        return [SlotSet("carbon_question", f"to:{destination}")]
    if origin:
        dispatcher.utter_message(text=f"I can compare that straight away. Which city would you go to from {origin}?")
        return [SlotSet("carbon_question", f"from:{origin}")]
    dispatcher.utter_message(
        text="I can compare train, car and flight straight away. Which two cities? For example: Berlin to Paris.",
        buttons=PLAN_TRIP_BUTTONS,
    )
    return [SlotSet("carbon_question", "?")]


def answer_carbon_question(dispatcher: CollectingDispatcher, tracker: Tracker) -> Optional[List[Dict[Text, Any]]]:
    """Events if this was a carbon question that is now handled, or None to show the current trip as before."""
    if not is_carbon_question(tracker):
        return None
    origin, destination = route_in_text(tracker.latest_message.get("text") or "")
    trip_origin, trip_destination = tracker.get_slot("origin"), tracker.get_slot("destination")
    if trip_origin and trip_destination:
        if not origin and not destination:
            return None
        origin, destination = origin or trip_origin, destination or trip_destination
        if (origin, destination) == (trip_origin, trip_destination):
            return None
        return show_carbon(dispatcher, origin, destination)
    if not origin and not destination:
        origin, destination = trip_origin, trip_destination
    return _show_or_ask(dispatcher, origin, destination)


def _open_question(tracker: Tracker) -> Optional[Text]:
    """The open carbon question, if the bot asked it at most two user messages ago."""
    value = tracker.get_slot("carbon_question")
    if not value:
        return None
    user_messages = 0
    for event in reversed(tracker.events):
        if event.get("event") == "user":
            user_messages += 1
        elif event.get("event") == "slot" and event.get("name") == "carbon_question":
            return value if user_messages <= 2 else None
    return None


def finish_carbon_question(dispatcher: CollectingDispatcher, tracker: Tracker) -> Optional[List[Dict[Text, Any]]]:
    """Use this message as the missing city or cities, or return None if it is about something else."""
    text = tracker.latest_message.get("text") or ""
    waiting = _open_question(tracker)
    if not waiting or text.startswith("/") or re.search(r"\b(plan|book|hotels?|stay)\b", text, re.IGNORECASE):
        return None
    facts = extract_extra_trip_facts(text, exclude_slot="")
    origin, destination = route_in_text(text)
    if not (origin or destination) or "budget" in facts or "travel_dates" in facts:
        return None
    if not (origin and destination):
        city = origin or destination
        if waiting.startswith("to:"):
            origin, destination = city, waiting[3:]
        elif waiting.startswith("from:"):
            origin, destination = waiting[5:], city
    return _show_or_ask(dispatcher, origin, destination)
