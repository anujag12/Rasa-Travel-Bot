"""Validation for the trip form and the handover form."""

import re
from typing import Any, Dict, List, Text

from rasa_sdk import FormValidationAction, Tracker
from rasa_sdk.executor import CollectingDispatcher

from .carbon_question import is_carbon_question, show_carbon
from .city_facts import cities_in_text, route_in_text
from .config import (
    BARE_AFFIRMATIONS,
    BUDGET_ANY_PHRASES,
    DATE_QUICK_REPLIES,
    MAX_DESTINATIONS,
    HELP_WORDS,
    LOCATE_BUTTON,
    OTHER_CITY_BUTTON,
    RESET_REQUEST,
    SUPPORTED_DESTINATION_CITIES,
    SUPPORTED_ORIGIN_CITIES,
    UNLIMITED_BUDGET,
    city_buttons,
    same_city_text,
    trip_stops,
)
from .dates import MONTH_NAMES, _MONTH_RE, clean_date_text, extract_date_phrase, find_past_date_problem
from .places import (
    TO_INFINITIVE_VERBS,
    _CITY_MATCHER,
    extract_extra_trip_facts,
    find_origin_destination_in_text,
    offer_country_cities,
    parse_budget_text,
    parse_priority,
    suggest_country_cities,
)
from .services import classify_place

# Exact phrases for "add another stop?". A separate set from BARE_AFFIRMATIONS,
# because there "yes" means "not an answer, ignore" and here it is the answer.
ADD_STOP_YES_PHRASES = {"yes", "yeah", "yep", "yup", "sure", "add", "another", "add a stop", "add another city", "add another stop"}
ADD_STOP_NO_PHRASES = {"no", "nope", "nah", "that's it", "thats it", "im done", "i'm done", "finished", "no thanks"}


# Messages that are clearly not an answer to the open question. Answer them, then the form asks again.
SIDE_REPLIES = {
    "thank": "You're welcome!", "goodbye": "Bye for now! Your trip stays here if you want to finish it.",
    "ask_booking": "utter_booking", "ask_practical": "utter_practical", "express_frustration": "utter_frustration",
    "out_of_scope": "I'm focused on lower-carbon travel, so I can't help with that.",
    "ask_carbon_footprint": "I'll show the carbon for every option as soon as I have your route.",
    "request_transport_mode": "Noted. I'll compare train, car and flight once I have your route.",
}
LEAD_WORDS = re.compile(r"^(?:i'?m in|i live in|from|to|then|and|maybe|thinking|leaving from|starting in|let'?s do|i'?d love to see|we'?d set off from)\s+|\s+(?:please|pls|i think|after that)$", re.IGNORECASE)


def nearest_curated_city(text, cities):
    """"to Prais" -> Paris. Compares the words left after the lead-in with our own cities (at most 2 edits)."""
    core = LEAD_WORDS.sub("", LEAD_WORDS.sub("", (text or "").strip())).strip(" .!?").lower()
    if len(core) < 4 or len(core.split()) > 1:
        return None

    def distance(a, b):  # edit distance that counts a swap of two neighbouring letters as one edit
        d = [[i + j if i * j == 0 else 0 for j in range(len(b) + 1)] for i in range(len(a) + 1)]
        for i in range(1, len(a) + 1):
            for j in range(1, len(b) + 1):
                d[i][j] = min(d[i-1][j] + 1, d[i][j-1] + 1, d[i-1][j-1] + (a[i-1] != b[j-1]))
                if i > 1 and j > 1 and a[i-1] == b[j-2] and a[i-2] == b[j-1]:
                    d[i][j] = min(d[i][j], d[i-2][j-2] + 1)
        return d[-1][-1]

    score, city = min((distance(core, c.lower()), c) for c in cities)
    return city if score <= (1 if len(core) < 6 else 2) else None


def answered_side_message(slot_value, dispatcher, tracker, cities=None):
    """True if the message was a side question that is now answered. Needs a confident intent."""
    latest = tracker.latest_message
    text, intent = latest.get("text") or "", latest.get("intent") or {}
    if text.startswith("/") or not isinstance(slot_value, str) or slot_value.strip() != text.strip():
        return False
    if (intent.get("confidence") or 0) < 0.7:
        return False
    if len(cities_in_text(text)) >= 2 and is_carbon_question(tracker):
        show_carbon(dispatcher, *route_in_text(text))   # "how much CO2 is London to Rome?" asked in the middle of a trip
        return True
    if len(cities_in_text(text)) >= 2:
        return False                      # a list of cities is an answer, whatever the intent says
    if cities and len(text.split()) <= 4 and any(c.lower() in text.lower() for c in cities):
        return False                      # "Lisbon thanks" is still an answer
    if intent.get("name") == "ask_recommendation":
        from .results import ActionGetEcoRecommendations, hotel_question_city
        if hotel_question_city(text):
            ActionGetEcoRecommendations().run(dispatcher, tracker, {})
        else:
            dispatcher.utter_message(text="I'll suggest eco hotels and activities as soon as I have your route.")
        return True
    reply = SIDE_REPLIES.get(intent.get("name"))
    if not reply:
        return False
    dispatcher.utter_message(**({"response": reply} if reply.startswith("utter_") else {"text": reply}))
    return True


def form_answer_guard(slot_value, dispatcher):
    """Handle typed text that is not an answer to the open trip question.

    Without it, "yes" or "reset" would be checked as a city ("Did you mean
    Chambésy?"), and "reset" would even be accepted as an origin.
      - same city twice  -> explain
      - a reset phrase   -> clear the trip and ask again
      - a bare "yes"/"ok" or a help word -> ignore quietly (help gets a hint)
    Returns a slot dict for the validator to return, or None for a normal answer.
    """
    if not isinstance(slot_value, str):
        # e.g. a budget that is already a number: certainly an answer.
        return None
    text = slot_value.strip()
    if not text:
        return None
    same_city = re.fullmatch(r"\s*(?:from\s+)?([A-Za-z]+)\s+to\s+\1\s*[.!]*\s*", text, re.IGNORECASE)
    if same_city and same_city.group(1).lower() in {c.lower() for c in SUPPORTED_DESTINATION_CITIES}:
        city = same_city.group(1).title()
        dispatcher.utter_message(text=same_city_text(city))
        return {}
    if RESET_REQUEST.match(text):
        dispatcher.utter_message(text="Okay, starting fresh.")
        return {"origin": None, "destination": None, "travel_dates": None, "budget": None, "sustainability_level": None}
    lowered = text.lower().rstrip(".!?")
    if lowered in BARE_AFFIRMATIONS:
        return {}
    if lowered in HELP_WORDS:
        dispatcher.utter_message(
            text=(
                "No problem - just tap one of the options, or type your answer. "
                "The ← Back button at the top steps back, and Reset starts over."
            )
        )
        return {}
    return None


def date_looks_valid(value: Text) -> bool:
    """A real date has a month name, a date keyword or a numeric pattern, and a possible day."""
    lower = value.lower()
    for m in re.finditer(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH_RE}\b|\b{_MONTH_RE}\s+(\d{{1,2}})\b", lower):
        day = int(m.group(1) or m.group(2))
        if day < 1 or day > 31:
            return False
    if extract_date_phrase(value):
        return True
    if re.search(r"\b\d{1,2}[/.\-]\d{1,2}(?:[/.\-]\d{2,4})?\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}\s*(?:to|-)\s*\d{1,2}\b", lower):
        return True
    return bool(set(re.findall(r"[a-z]+", lower)) & ValidateTripForm.DATE_KEYWORDS)


class ValidateTripForm(FormValidationAction):
    """Validates the slots of the trip-planning form."""

    def name(self) -> Text:
        return "validate_trip_form"

    async def required_slots(self, domain_slots: List[Text], dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]) -> List[Text]:
        """Build the slot list on the fly, so a multi-city trip can loop.

        Once the destination is set we ask add_another_stop. A "yes" adds next_stop, and
        validate_next_stop resets add_another_stop so it is asked again, until the user says no.
        The loop is skipped when dates and budget are already known: that is a fully
        front-loaded message, and asking "add another stop?" would only delay the results.
        """
        slots = ["origin", "destination"]
        already_complete = tracker.get_slot("travel_dates") and tracker.get_slot("budget")
        room_for_more = 1 + len(tracker.get_slot("extra_destinations") or []) < MAX_DESTINATIONS
        if tracker.get_slot("destination") and not already_complete and room_for_more:
            slots.append("add_another_stop")
            if tracker.get_slot("add_another_stop") == "yes":
                slots.append("next_stop")
        slots += ["travel_dates", "budget", "sustainability_level"]
        return slots

    def validate_add_another_stop(self, slot_value, dispatcher, tracker, domain):
        # Count messages: if a rejection was already sent, skip the generic re-ask
        # (see skip_generic_reask in domain.yml).
        before = len(dispatcher.messages)
        result = self._validate_add_another_stop_core(slot_value, dispatcher, tracker, domain)
        if result.get("add_another_stop") is None and len(dispatcher.messages) > before:
            result = dict(result)
            result["skip_generic_reask"] = True
        return result

    def _validate_add_another_stop_core(self, slot_value, dispatcher, tracker, domain):
        if not slot_value or not slot_value.strip():
            return {"add_another_stop": None}
        lowered = slot_value.strip().lower().rstrip(".!?")
        if lowered in ADD_STOP_YES_PHRASES or "add" in lowered:
            return {"add_another_stop": "yes"}
        if lowered in ADD_STOP_NO_PHRASES or any(w in lowered for w in ("that", "done", "finish", "no more", "nothing else", "just the", "only")):
            return {"add_another_stop": "no"}
        dispatcher.utter_message(
            text="Sorry, I didn't catch that - want to add another stop, or is that the whole trip?",
            buttons=[
                {"title": "Add another city", "payload": "yes"},
                {"title": "That's the whole trip", "payload": "no"},
            ],
        )
        return {"add_another_stop": None}

    def validate_next_stop(self, slot_value, dispatcher, tracker, domain):
        # Same wrapping as above: a rejection here has its own message already.
        before = len(dispatcher.messages)
        result = self._validate_next_stop_core(slot_value, dispatcher, tracker, domain)
        if (
            result.get("next_stop") is None
            and result.get("extra_destinations") is None
            and len(dispatcher.messages) > before
        ):
            result = dict(result)
            result["skip_generic_reask"] = True
        return result

    def _validate_next_stop_core(self, slot_value, dispatcher, tracker, domain):
        if not slot_value or not slot_value.strip():
            return {"next_stop": None}
        # A stop follows the same rules as a destination.
        result = self._validate_destination_core(slot_value, dispatcher, tracker, domain)
        city = result.get("destination")
        if not city:
            return {"next_stop": None}
        already = {c.lower() for c in trip_stops(tracker)}
        if city.lower() in already:
            dispatcher.utter_message(
                text=f"{city} is already part of this trip - pick a different city, or say that's the whole trip."
            )
            return {"next_stop": None}
        extras = (tracker.get_slot("extra_destinations") or []) + [city]
        if 1 + len(extras) >= MAX_DESTINATIONS:
            dispatcher.utter_message(
                text=(
                    f"Added {city} to your trip. That's the maximum of {MAX_DESTINATIONS} destinations for one trip - "
                    "for a bigger itinerary, the Talk to a human button passes it to an advisor."
                )
            )
        else:
            dispatcher.utter_message(text=f"Added {city} to your trip.")
        return {
            "next_stop": None,
            "extra_destinations": extras,
            # Reset, so required_slots() asks "add another stop?" again.
            "add_another_stop": None,
        }

    def _resolve_unlisted_place(self, slot, value, dispatcher, cities, region_text, curated_note=None):
        """Handle a place that is not one of our cities: suggest a typo fix, or say what it is."""
        # Only origin re-prompts get the locate button - it names where you are, not where you're going.
        locate = [LOCATE_BUTTON] if slot == "origin" else []
        # Typos are fixed before geocoding, which fails on misspellings. Short values only: a long
        # sentence can look like some city by accident. It is only a suggestion; the user confirms.
        # A suggestion equal to the input is skipped, or "Delhi" would ask "Did you mean Delhi?" forever.
        suggestion = _CITY_MATCHER.suggest(value) if len(value.split()) <= 6 else None
        if suggestion and suggestion.strip().lower() != value.strip().lower():
            dispatcher.utter_message(
                text=f"Did you mean {suggestion}?",
                buttons=[{"title": suggestion, "payload": suggestion}] + [OTHER_CITY_BUTTON],
            )
            return {slot: None}

        kind, info = classify_place(value)
        if kind == "region":
            dispatcher.utter_message(text=region_text, buttons=city_buttons(cities) + locate + [OTHER_CITY_BUTTON])
            return {slot: None}
        if kind == "city":
            _, _, real_city_name = info
            # The geocoder finds some place for almost any text, so only skip the
            # confirmation when its name equals what was typed.
            if real_city_name.strip().lower() == value.strip().lower():
                if curated_note:
                    dispatcher.utter_message(text=curated_note.format(real_city_name))
                return {slot: real_city_name}
            dispatcher.utter_message(
                text=f"Did you mean {real_city_name}?",
                buttons=[{"title": real_city_name, "payload": real_city_name}] + [OTHER_CITY_BUTTON],
            )
            return {slot: None}
        dispatcher.utter_message(
            text=(
                f"I couldn't find '{value}' as a real place. "
                f"Please tap a button, or type one of: {', '.join(cities)}."
            ),
            buttons=city_buttons(cities) + locate + [OTHER_CITY_BUTTON],
        )
        return {slot: None}

    def _accept_city(self, slot, other_slot, match, slot_value, dispatcher, tracker):
        """Accept a city, and take other trip facts from the same message (never the same city twice)."""
        result: Dict[str, Any] = {slot: match}
        extras = extract_extra_trip_facts(slot_value, exclude_slot=slot)
        if extras.get(other_slot) and extras[other_slot].lower() == match.lower():
            dispatcher.utter_message(text=same_city_text(match))
            return {slot: None}
        noted = []
        for slot_name in (other_slot, "budget", "travel_dates"):
            if slot_name in extras and tracker.get_slot(slot_name) is None:
                result[slot_name] = extras[slot_name]
                noted.append(f"{slot_name.replace('_', ' ')}: {extras[slot_name]}")
        if noted:
            dispatcher.utter_message(text=f"Got it — I've also noted {', '.join(noted)}, so I won't ask again.")
        return result

    def validate_origin(self, slot_value, dispatcher, tracker, domain):
        guarded = form_answer_guard(slot_value, dispatcher)
        if guarded is not None:
            return guarded if guarded else {"origin": None}
        if answered_side_message(slot_value, dispatcher, tracker, SUPPORTED_ORIGIN_CITIES):
            return {"origin": None}
        latest = tracker.latest_message.get("text") or ""
        if tracker.get_slot("destination") and re.search(r"\bthen\b", latest, re.IGNORECASE) and "from " not in latest.lower() and len(cities_in_text(latest)) >= 2:
            # "Paris, then Rome, then Berlin" just opened the trip. It lists the stops, not the start city.
            return {"origin": None}
        # Count messages, as above (skip_generic_reask in domain.yml).
        before = len(dispatcher.messages)
        result = self._validate_origin_core(slot_value, dispatcher, tracker, domain)
        destination = tracker.get_slot("destination")
        chosen = result.get("origin")
        if destination and chosen and chosen.strip().lower() == destination.strip().lower():
            dispatcher.utter_message(
                text=f"{destination} is already your destination, so that isn't a trip. Where are you travelling from?",
                buttons=city_buttons([c for c in SUPPORTED_ORIGIN_CITIES if c.lower() != destination.lower()]) + [LOCATE_BUTTON, OTHER_CITY_BUTTON],
            )
            return {"origin": None, "skip_generic_reask": True}
        if chosen is None and len(dispatcher.messages) > before:
            result = dict(result)
            result["skip_generic_reask"] = True
        return result

    def _validate_origin_core(self, slot_value, dispatcher, tracker, domain):
        """Accept a supported origin (any letter case), or work out what else was typed."""
        if not slot_value or not slot_value.strip():
            # Silent: a slot reset also arrives as an empty value, and a message here caused a cascade.
            return {"origin": None}

        match = next((c for c in SUPPORTED_ORIGIN_CITIES if c.lower() == slot_value.strip().lower()), None)
        if not match:
            # The city may sit inside a longer sentence ("I have 800 euros, from Berlin...").
            match, _ = find_origin_destination_in_text(slot_value, prefer="origin")
        if not match:
            match = nearest_curated_city(slot_value, SUPPORTED_ORIGIN_CITIES)
        if not match:
            # Check countries first: a country's own cities are a better answer than an
            # unrelated list or a typo suggestion.
            country_match = suggest_country_cities(slot_value)
            if country_match:
                offer_country_cities(dispatcher, *country_match, is_origin=True)
                return {"origin": None}

            # Origin needs no hotel data, so any real city works.
            return self._resolve_unlisted_place(
                "origin", slot_value, dispatcher, SUPPORTED_ORIGIN_CITIES,
                f"'{slot_value}' is a country or region, not a specific city - I need a specific starting "
                "city to look up flights and distance from. Try naming a city, tap one below, or talk to "
                "a human advisor.",
            )

        return self._accept_city("origin", "destination", match, slot_value, dispatcher, tracker)

    def validate_destination(self, slot_value, dispatcher, tracker, domain):
        guarded = form_answer_guard(slot_value, dispatcher)
        if guarded is not None:
            return guarded if guarded else {"destination": None}
        if answered_side_message(slot_value, dispatcher, tracker, SUPPORTED_DESTINATION_CITIES):
            return {"destination": None}
        # Same message counting as validate_origin.
        before = len(dispatcher.messages)
        result = self._validate_destination_core(slot_value, dispatcher, tracker, domain)
        origin = tracker.get_slot("origin")
        chosen = result.get("destination")
        if origin and chosen and chosen.strip().lower() == origin.strip().lower():
            # Otherwise "Berlin -> Berlin" would be accepted as a 0 km trip.
            dispatcher.utter_message(
                text=f"You're already starting from {origin}, so that isn't a trip. Where would you like to go instead?",
                buttons=city_buttons([c for c in SUPPORTED_DESTINATION_CITIES if c.lower() != origin.lower()]) + [OTHER_CITY_BUTTON],
            )
            return {"destination": None, "skip_generic_reask": True}
        if chosen is None and len(dispatcher.messages) > before:
            result = dict(result)
            result["skip_generic_reask"] = True
        return result

    def _validate_destination_core(self, slot_value, dispatcher, tracker, domain):
        """Accept a curated destination, or steer the user to one.

        A country like "India" is real but we have no data for it, so we guide the user
        to a city that gives a useful answer, not only check that the place exists.
        """
        if not slot_value or not slot_value.strip():
            # Silent: a slot reset also arrives as an empty value, and a message here caused a cascade.
            return {"destination": None}

        match = next((c for c in SUPPORTED_DESTINATION_CITIES if c.lower() == slot_value.strip().lower()), None)

        if not match:
            # "Paris, then Amsterdam, then Berlin": take the stops one at a time. Runs before the from/to fallback,
            # which extracts only ONE city. Needs no "from": "from Berlin to Amsterdam" is one trip.
            lower_val = slot_value.lower()
            mentioned = [c for c in SUPPORTED_DESTINATION_CITIES if c.lower() in lower_val]
            if len(mentioned) >= 2 and "from " not in lower_val:
                dispatcher.utter_message(
                    text=(
                        f"A multi-city trip - starting with {mentioned[0]}. I'll ask about the rest "
                        "(" + ", ".join(mentioned[1:MAX_DESTINATIONS]) + ") as extra stops right after."
                    )
                )
                match = mentioned[0]

            # Not multi-city: the one city may be inside a longer sentence.
            _, match = find_origin_destination_in_text(slot_value, prefer="destination")
        if not match:
            match = nearest_curated_city(slot_value, SUPPORTED_DESTINATION_CITIES)

        if not match:
            # Countries first, as in _validate_origin_core ("Rawanda" -> Rwanda).
            country_match = suggest_country_cities(slot_value)
            if country_match:
                offer_country_cities(dispatcher, *country_match)
                return {"destination": None}

        if not match:
            # With "X to Y" where Y is unsupported, check Y alone: the whole sentence gives a worse match.
            effective_value = slot_value
            to_idx = slot_value.lower().find(" to ")
            if to_idx != -1:
                tail = slot_value[to_idx + 4:].strip().rstrip(".!?").split()
                if tail and tail[0].lower() not in TO_INFINITIVE_VERBS:
                    effective_value = tail[0]

            # Not one of our cities does not mean rejected. It may be a real city (we still give
            # distance and activities, only no hotels), a country or region (too broad for one
            # destination, like "India"), or not a place at all.
            return self._resolve_unlisted_place(
                "destination", effective_value, dispatcher, SUPPORTED_DESTINATION_CITIES,
                f"'{effective_value}' is a country or region, not a specific city, so I can't plan a single "
                "destination there directly. Try naming a specific city, tap one of our fully-supported "
                "destinations below, or talk to a human advisor for broader region planning.",
                "{} isn't one of our fully-curated destinations, so I don't have eco-hotel "
                "or flight data for it - but I can still estimate its carbon footprint and suggest nearby "
                "activities using real location data.",
            )

        return self._accept_city("destination", "origin", match, slot_value, dispatcher, tracker)

    # Words that show an answer is about dates. Not real parsing, just enough to reject nonsense. "date" and
    # "dates" are left out on purpose: "asdkjaslkdjalskd not a real date" contains "date" and got through.
    DATE_KEYWORDS = set(MONTH_NAMES) | {
        "flexible", "weekend", "week", "weeks", "month", "months",
        "tomorrow", "today", "tonight", "next", "this", "later", "soon",
        "asap", "anytime", "any", "spring", "summer",
        "autumn", "fall", "winter", "jan", "feb", "mar", "apr", "jun",
        "jul", "aug", "sep", "sept", "oct", "nov", "dec",
    }

    def validate_travel_dates(self, slot_value, dispatcher, tracker, domain):
        guarded = form_answer_guard(slot_value, dispatcher)
        if guarded is not None:
            return guarded if guarded else {"travel_dates": None}
        vague_date = re.search(r"holiday|exam|easter|christmas|semester|term|not sure", str(slot_value or ""), re.IGNORECASE)
        if not vague_date and not date_looks_valid(str(slot_value or "")) and answered_side_message(slot_value, dispatcher, tracker, None):
            return {"travel_dates": None}
        if not slot_value or not slot_value.strip():
            # Silent: a slot reset also arrives as an empty value, and a message here caused a cascade.
            return {"travel_dates": None}

        value = slot_value.strip()

        past_problem = find_past_date_problem(value)
        if past_problem:
            dispatcher.utter_message(
                text=past_problem,
                buttons=DATE_QUICK_REPLIES,
            )
            return {"travel_dates": None}

        # Bare digits ("500") are more likely a budget typed at the wrong question than a
        # date; a date has a date word or a separator ("15/03", "10-14").
        is_purely_numeric = bool(re.fullmatch(r"\d+", value))
        if date_looks_valid(value) and not is_purely_numeric:
            # A long sentence is cut down to its date phrase; short answers stay as typed.
            phrase = extract_date_phrase(value) if len(value.split()) > 3 else None
            return {"travel_dates": phrase or clean_date_text(value)}

        if vague_date:
            dispatcher.utter_message(text="I'll treat your dates as flexible for now. You can change them later.")
            return {"travel_dates": "flexible"}
        dispatcher.utter_message(
            text=(
                f"'{value}' doesn't look like a date - try something like \"10 to 14 October\", "
                "\"next month\", or \"flexible\", or tap an option below."
            ),
            buttons=DATE_QUICK_REPLIES,
        )
        return {"travel_dates": None}

    def validate_sustainability_level(self, slot_value, dispatcher, tracker, domain):
        guarded = form_answer_guard(slot_value, dispatcher)
        if guarded is not None:
            return guarded if guarded else {"sustainability_level": None}
        if not parse_priority(slot_value or "") and answered_side_message(slot_value, dispatcher, tracker, None):
            return {"sustainability_level": None}
        level = parse_priority(slot_value) if slot_value else None
        if level:
            return {"sustainability_level": level}
        if slot_value and str(slot_value).strip():
            dispatcher.utter_message(text="I didn't catch that - pick one of the options, or say skip.")
        return {"sustainability_level": None}

    def validate_budget(self, slot_value, dispatcher, tracker, domain):
        guarded = form_answer_guard(slot_value, dispatcher)
        if guarded is not None:
            return guarded if guarded else {"budget": None}
        vague = re.search(r"cheap|not much|student|no idea|normal|tight|low|don'?t know", str(slot_value or ""), re.IGNORECASE)
        if not vague and not re.search(r"\d", str(slot_value or "")) and answered_side_message(slot_value, dispatcher, tracker, None):
            return {"budget": None}
        if slot_value is None or not str(slot_value).strip():
            # Silent: a slot reset also arrives as an empty value, and a message here caused a cascade.
            return {"budget": None}
        if str(slot_value).strip().lower() in BUDGET_ANY_PHRASES:
            return {"budget": UNLIMITED_BUDGET}
        value, note = parse_budget_text(slot_value)
        # The entity can hold only part of the text ("2" of "2 thousand") and wins over the
        # raw text, so re-read the message when it gives a different number.
        raw_text = tracker.latest_message.get("text") or ""
        if raw_text and not raw_text.startswith("/") and len(raw_text.split()) <= 4:
            raw_value, raw_note = parse_budget_text(raw_text)
            if raw_value is not None and raw_value != value:
                value, note = raw_value, raw_note
        if value is None and vague:
            dispatcher.utter_message(text="No problem, I'll plan with a careful €500. You can change it later.")
            return {"budget": 500.0}
        if value is None:
            dispatcher.utter_message(text="Please give your budget as a number in euros, e.g. 600 or €600.")
            return {"budget": None}
        if value <= 0:
            dispatcher.utter_message(text="Please provide a budget greater than zero.")
            return {"budget": None}
        if note:
            dispatcher.utter_message(text=note)
        return {"budget": value}


class ValidateHandoverForm(FormValidationAction):
    """Validates the email asked for before a human handover."""

    def name(self) -> Text:
        return "validate_handover_form"

    def validate_user_email(self, slot_value, dispatcher, tracker, domain):
        if slot_value and "@" in slot_value and "." in slot_value.split("@")[-1]:
            return {"user_email": slot_value}
        dispatcher.utter_message(text="That doesn't look like a valid email address (e.g. name@example.com). Could you try again?")
        return {"user_email": None}
