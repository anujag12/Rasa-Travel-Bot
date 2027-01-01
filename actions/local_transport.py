"""Public transport availability for a city: a "Getting around" card, from live stop counts plus a curated overview."""

import re
import threading
from typing import Any, Dict, Text

from rasa_sdk import Action, Tracker
from rasa_sdk.events import FollowupAction
from rasa_sdk.executor import CollectingDispatcher

from .config import SUPPORTED_DESTINATION_CITIES, load_eco_data
from .places import find_origin_destination_in_text, looks_like_trip_opener
from .services import classify_place, search_public_transport

TRANSPORT_CUES = re.compile(
    r"public[ _]transport|transit|\bmetro|subway|underground|\btrams?\b|\bbus(?:es)?\b|\btrains?\b|"
    r"getting around|get(?:ting)? (?:around|about)|around the city|local transport|transport|"
    r"mov(?:e|ing) (?:around|about)|place to place|(?:without|need|hir\w+|rent\w*) a car|commut|walkable|on foot|day (?:ticket|pass)|taxis?\b",
    re.IGNORECASE,
)


def transport_level(counts: Dict[str, int]) -> Text:
    """excellent / good / limited from the stop counts within 1 km of the centre."""
    rail_like = counts["rail"] + counts["metro"] + counts["tram"]
    total = rail_like + counts["bus"]
    if rail_like >= 8 and total >= 30:
        return "excellent"
    if rail_like >= 2 and total >= 12:
        return "good"
    return "limited"


def prefetch_public_transport(city: Text) -> None:
    """Warm the cache in the background, so the answer is quick if the user asks next."""
    threading.Thread(target=search_public_transport, args=(city,), daemon=True).start()


def build_transit_card(city: Text) -> Dict[str, Any]:
    """Combine the live counts (or None) with the curated overview (or None) for one city."""
    counts = search_public_transport(city)
    overview = load_eco_data().get("public_transport", {}).get(city.strip().lower())
    return {
        "type": "transit_card",
        "city": city,
        "level": transport_level(counts) if counts else None,
        "counts": counts,
        "systems": overview["systems"] if overview else None,
        "tickets": overview["tickets"] if overview else None,
        "tip": "Public transport, walking and cycling keep your local emissions lowest.",
    }


def transit_text(card: Dict[str, Any]) -> Text:
    """Plain-text version of the card (screen readers and text-only channels)."""
    lines = [f"Getting around in {card['city']}:"]
    counts = card["counts"]
    if counts:
        lines.append(
            f"- Live check (OpenStreetMap, within 1 km of the centre): {card['level']} public transport - about "
            f"{counts['rail'] + counts['metro']} rail/metro, {counts['tram']} tram and {counts['bus']} bus stops."
        )
    else:
        lines.append("- I couldn't get live stop data right now, so treat this as a general overview.")
    if card["systems"]:
        lines.append(f"- Systems: {', '.join(card['systems'])}.")
        lines.append(f"- Tickets: {card['tickets']}")
    lines.append(f"- {card['tip']}")
    return "\n".join(lines)


def city_from_message(tracker: Tracker) -> Text:
    """The city asked about: the entity, a capitalised place after "in/to/around", a known city, or the trip destination."""
    latest = tracker.latest_message
    for entity in latest.get("entities", []):
        if entity.get("entity") in ("destination", "origin") and entity.get("value"):
            return entity["value"].strip()
    text = latest.get("text") or ""
    match = re.search(r"\b(?:in|to|around|at|for)\s+([A-Z][A-Za-z'.-]+(?:\s+[A-Z][A-Za-z'.-]+)?)\s*[?.!]*$", text)
    if match:
        return match.group(1)
    _, known = find_origin_destination_in_text(text, prefer="destination")
    return known or tracker.get_slot("destination") or ""


class ActionShowPublicTransport(Action):
    """Answer "how do I get around in <city>?" with a public transport card."""

    def name(self) -> Text:
        return "action_show_public_transport"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        text = tracker.latest_message.get("text") or ""
        if not text.startswith("/") and not TRANSPORT_CUES.search(text):
            # No transport word: the intent was misread. A trip or a lone city means the user wants to plan.
            from .results import ActionGetEcoRecommendations, hotel_question_city  # here, not at the top: results imports this module

            if hotel_question_city(text):
                ActionGetEcoRecommendations().run(dispatcher, tracker, domain)
                return [FollowupAction("action_listen")]
            _, lone_city = find_origin_destination_in_text(text, prefer="destination")
            if looks_like_trip_opener(text) or lone_city:
                return [FollowupAction("action_start_trip_from_free_text")]
            return [FollowupAction("action_default_fallback")]
        city = city_from_message(tracker)
        if not city:
            dispatcher.utter_message(
                text="Which city? Tap one, or ask e.g. \"public transport in Munich\".",
                buttons=[
                    {"title": c, "payload": '/ask_public_transport{"destination": "' + c + '"}'}
                    for c in SUPPORTED_DESTINATION_CITIES[:6]
                ],
            )
            return []
        kind, info = classify_place(city)
        if kind == "city":
            city = info[2]  # the geocoder's clean name, e.g. "munchen" -> "Munich"
        elif kind == "region":
            dispatcher.utter_message(
                text=f"'{city}' is a country or region - I need a specific city to check public transport. Which city?",
            )
            return []
        elif city.lower() not in {c.lower() for c in SUPPORTED_DESTINATION_CITIES}:
            dispatcher.utter_message(text=f"I couldn't find '{city}' as a real place. Could you check the spelling?")
            return []
        card = build_transit_card(city)
        dispatcher.utter_message(text=transit_text(card), json_message=card)
        return []
