"""The trip flow: asking questions, starting a trip from free text, resetting, reopening and editing."""

import re
from typing import Any, Dict, List, Text

from rasa_sdk import Action, Tracker
from rasa_sdk.events import FollowupAction, SlotSet
from rasa_sdk.executor import CollectingDispatcher

from .carbon_question import finish_carbon_question
from .config import (
    BARE_AFFIRMATIONS,
    DATE_QUICK_REPLIES,
    HELP_WORDS,
    LOCATE_BUTTON,
    MAX_DESTINATIONS,
    OTHER_CITY_BUTTON,
    PLAN_TRIP_BUTTONS,
    PRIORITY_BUTTONS,
    RESET_REQUEST,
    SUPPORTED_DESTINATION_CITIES,
    SUPPORTED_ORIGIN_CITIES,
    UNLIMITED_BUDGET,
    city_buttons,
    format_budget,
    load_eco_data,
    same_city_text,
    trip_stops,
)
from .dates import clean_date_text, extract_date_phrase
from .places import (
    TO_INFINITIVE_VERBS,
    _CITY_MATCHER,
    extract_country_candidate,
    extract_extra_trip_facts,
    find_all_mentioned_cities_in_order,
    find_origin_destination_in_text,
    last_mentioned_city,
    looks_like_trip_opener,
    parse_priority,
)
from .results import ActionGetEcoRecommendations, hotel_question_city, show_trip_results
from .services import classify_place


class ActionAskTripFormOrigin(Action):
    """Ask for the origin with city buttons."""

    def name(self) -> Text:
        return "action_ask_trip_form_origin"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        if tracker.get_slot("skip_generic_reask"):
            return [SlotSet("skip_generic_reask", None)]
        dispatcher.utter_message(
            text="Where are you travelling from? Tap a city, or type one.",
            buttons=city_buttons(SUPPORTED_ORIGIN_CITIES) + [LOCATE_BUTTON, OTHER_CITY_BUTTON],
        )
        return []


class ActionAskTripFormDestination(Action):
    """Ask for the destination, limited to cities we have real data for."""

    def name(self) -> Text:
        return "action_ask_trip_form_destination"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        if tracker.get_slot("skip_generic_reask"):
            return [SlotSet("skip_generic_reask", None)]
        dispatcher.utter_message(
            text="Where would you like to travel? Tap a city, or type one of our supported destinations.",
            buttons=city_buttons(SUPPORTED_DESTINATION_CITIES) + [OTHER_CITY_BUTTON],
        )
        return []


class ActionAskTripFormAddAnotherStop(Action):
    """Asked after the destination and again after each extra stop, until the user says that is the trip."""

    def name(self) -> Text:
        return "action_ask_trip_form_add_another_stop"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        if tracker.get_slot("skip_generic_reask"):
            return [SlotSet("skip_generic_reask", None)]
        route = " → ".join(trip_stops(tracker))
        dispatcher.utter_message(
            text=f"Your trip so far: {route}. Want to add another stop, or is that the whole trip?",
            buttons=[
                {"title": "Add another city", "payload": "yes"},
                {"title": "That's the whole trip", "payload": "no"},
            ],
        )
        return []


class ActionAskTripFormNextStop(Action):
    """Ask for the next stop, leaving out cities already in the trip."""

    def name(self) -> Text:
        return "action_ask_trip_form_next_stop"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        if tracker.get_slot("skip_generic_reask"):
            return [SlotSet("skip_generic_reask", None)]
        already = {c.lower() for c in trip_stops(tracker)}
        remaining = [c for c in SUPPORTED_DESTINATION_CITIES if c.lower() not in already]
        dispatcher.utter_message(
            text="Which city is the next stop?",
            buttons=city_buttons(remaining) + [OTHER_CITY_BUTTON],
        )
        return []


class ActionAskTripFormTravelDates(Action):
    """Ask for dates; the frontend shows a calendar picker for the json_message."""

    def name(self) -> Text:
        return "action_ask_trip_form_travel_dates"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        dispatcher.utter_message(
            text="When are you planning to travel? Pick exact dates below, tap a quick option, or choose flexible.",
            json_message={"type": "date_picker"},
            buttons=DATE_QUICK_REPLIES,
        )
        return []


class ActionAskTripFormBudget(Action):
    """Ask for the budget with preset buttons; typing still works."""

    def name(self) -> Text:
        return "action_ask_trip_form_budget"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        dispatcher.utter_message(
            text="What's your approximate budget for this trip, in euros? Tap an amount, type your own number, or choose no limit.",
            buttons=[
                {"title": "€500", "payload": "500"},
                {"title": "€1000", "payload": "1000"},
                {"title": "€2000", "payload": "2000"},
                # An explicit intent payload skips NLU. Plain "no limit" was once read
                # as the `deny` intent, which cancelled the whole form.
                {"title": "No budget limit", "payload": '/provide_budget{"budget": "' + str(int(UNLIMITED_BUDGET)) + '"}'},
            ],
        )
        return []


class ActionAskTripFormSustainabilityLevel(Action):
    """Ask what matters most. The answer decides how stays are ranked."""

    def name(self) -> Text:
        return "action_ask_trip_form_sustainability_level"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        dispatcher.utter_message(
            text=(
                "Last question: what matters most for this trip? It decides how I rank stays "
                "(routes always show the lowest-carbon option). Tap one, or say skip and I'll put the lowest carbon first."
            ),
            buttons=PRIORITY_BUTTONS,
        )
        return []


class ActionResetFallbackCount(Action):
    """Reset the fallback counter once the conversation is going well again."""

    def name(self) -> Text:
        return "action_reset_fallback_count"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        return [SlotSet("fallback_count", 0)]


class ActionResetTripSlots(Action):
    """Clear the trip slots before a new trip.

    A form only asks for empty slots, so "Plan another trip" with everything filled
    would just show the old trip again.
    """

    def name(self) -> Text:
        return "action_reset_trip_slots"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        if not tracker.active_loop.get("name"):
            # "Berlin to Paris" after "which two cities?" can look like a new trip.
            carbon = finish_carbon_question(dispatcher, tracker)
            if carbon is not None:
                return carbon + [FollowupAction("action_listen")]
        events = [
            SlotSet("carbon_question", None),
            SlotSet("origin", None),
            SlotSet("destination", None),
            SlotSet("travel_dates", None),
            SlotSet("budget", None),
            SlotSet("sustainability_level", None),
            SlotSet("transport_mode", None),
            SlotSet("nudged_from", None),
            SlotSet("mode_choice_logged", None),
            SlotSet("impact_asked", None),
            # Closing the form by hand leaves requested_slot on the open question, so the
            # next "yes" would be checked as that answer (e.g. as an origin).
            SlotSet("requested_slot", None),
            SlotSet("extra_destinations", []),
            SlotSet("add_another_stop", None),
            SlotSet("next_stop", None),
        ]
        # A whole trip misread as "plan a trip" ("planning London to Paris in October, 800 euros")
        # must keep its facts, so the form only asks for what is missing.
        text = tracker.latest_message.get("text") or ""
        if not text.startswith("/") and looks_like_trip_opener(text):
            facts = extract_extra_trip_facts(text, exclude_slot="")
            events += [SlotSet(k, facts[k]) for k in ("origin", "destination", "budget", "travel_dates") if k in facts]
        return events


class ActionStartTripFromFreeText(Action):
    """Start the trip form from a first message that already holds trip facts.

    ("I have €800, want to go from Berlin to Amsterdam in October".) Such a message can
    get low NLU confidence and fall to the fallback, losing every fact. Here the form
    starts fresh with what we extracted and only asks for what is missing.
    """

    def name(self) -> Text:
        return "action_start_trip_from_free_text"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        text = tracker.latest_message.get("text") or ""
        carbon = finish_carbon_question(dispatcher, tracker)
        if carbon is not None:
            return carbon + [FollowupAction("action_listen")]
        if hotel_question_city(text) and not looks_like_trip_opener(text):
            ActionGetEcoRecommendations().run(dispatcher, tracker, domain)   # a hotel question is not a trip request
            return [FollowupAction("action_listen")]
        events = ActionResetTripSlots().run(dispatcher, tracker, domain)
        extra = extract_extra_trip_facts(text, exclude_slot="")

        # "Paris, then Rome, then Berlin": keep every stop, in the order written. Needs
        # "then" and no "from", so a plain "from Berlin to Amsterdam" is not treated as a list.
        extra_stops_from_opener: List[Text] = []
        if "from " not in text.lower() and re.search(r"\bthen\b", text, re.IGNORECASE):
            mentioned_in_order = find_all_mentioned_cities_in_order(text, SUPPORTED_DESTINATION_CITIES)
            if len(mentioned_in_order) >= 2:
                extra["destination"] = mentioned_in_order[0]
                extra.pop("origin", None)
                extra_stops_from_opener = mentioned_in_order[1:MAX_DESTINATIONS]
                cap_note = (
                    f" A trip can have at most {MAX_DESTINATIONS} destinations, so I kept the first {MAX_DESTINATIONS}."
                    if len(mentioned_in_order) > MAX_DESTINATIONS else ""
                )
                dispatcher.utter_message(
                    text=(
                        f"A multi-city trip - starting with {mentioned_in_order[0]}. I'll ask about the rest "
                        "(" + ", ".join(extra_stops_from_opener) + ") as extra stops right after." + cap_note
                    )
                )

        same_city_rejected = False
        pair = re.search(r"\b([A-Za-z]+)\s+to\s+\1\b", text, re.IGNORECASE)
        if pair and pair.group(1).lower() in {c.lower() for c in SUPPORTED_DESTINATION_CITIES}:
            extra.pop("origin", None)
            extra.pop("destination", None)
            dispatcher.utter_message(text=same_city_text(pair.group(1).title()))
            same_city_rejected = True
        if extra.get("origin") and extra.get("origin") == extra.get("destination"):
            # "from Rome to Rome": trust neither city. Keeping one left a half-set trip.
            dispatcher.utter_message(text=same_city_text(extra["origin"]))
            extra.pop("origin")
            extra.pop("destination")
            same_city_rejected = True
        # A lone city with no "leaving from" wording is a destination. The origin list is
        # scanned first, so "...Barcelona could work in spring" was planned FROM Barcelona.
        departure_words = re.search(r"\b(from|leave|leaving|depart|departing|starting|based|live in|living in)\b", text, re.IGNORECASE)
        if "origin" in extra and "destination" not in extra and not departure_words and not any(
            m.group(1).lower() not in TO_INFINITIVE_VERBS for m in re.finditer(r"\bto\s+([A-Za-z]+)", text, re.IGNORECASE)
        ):
            if extra["origin"] in SUPPORTED_DESTINATION_CITIES:
                extra["destination"] = extra.pop("origin")
        for slot_name in ("origin", "destination", "budget", "travel_dates"):
            if slot_name in extra:
                events.append(SlotSet(slot_name, extra[slot_name]))
        if extra_stops_from_opener:
            events.append(SlotSet("extra_destinations", extra_stops_from_opener))

        # A country in a short opener ("I want to go to Italy"). Found first because it
        # also stops "how about Portugal" being read as a question.
        country_candidate = None
        if "origin" not in extra and "destination" not in extra and not same_city_rejected:
            country_candidate = extract_country_candidate(text)

        looks_like_question = bool(re.search(r"\?\s*$|^\s*(is|are|what|how|tell me|does|do|can|which|where|who|why)\b", text, re.IGNORECASE))
        if looks_like_question and not country_candidate and not same_city_rejected and not looks_like_trip_opener(text):
            # "is Berlin green?" asks about a place; it is not a request to plan.
            dispatcher.utter_message(
                text="I can plan a lower-carbon trip there - want to start?",
                buttons=PLAN_TRIP_BUTTONS,
            )
            # Explicit listen: returning [] let the policy add the default fallback (two replies).
            return [FollowupAction("action_listen")]
        if "origin" not in extra and "destination" not in extra and not same_city_rejected:
            # A lone supported city inside a longer sentence is the destination.
            _, lone_city = find_origin_destination_in_text(text, prefer="destination")
            if lone_city:
                events.append(SlotSet("destination", lone_city))
            elif country_candidate:
                events.append(SlotSet("destination", country_candidate))
            elif not looks_like_question and len(text.split()) <= 4:
                # A bare unsupported place ("delhi") goes to the destination check, which gives an honest
                # "not curated / a region / not real" answer. Dropping it would re-ask the origin as if nothing was said.
                stripped = text.strip().rstrip(".!?").lower()
                is_ordinary_reply = (
                    stripped in BARE_AFFIRMATIONS or stripped in HELP_WORDS or RESET_REQUEST.match(text)
                )
                if not is_ordinary_reply:
                    latest_entities = tracker.latest_message.get("entities", [])
                    candidate = next(
                        (
                            e.get("value")
                            for e in latest_entities
                            if e.get("entity") in ("destination", "origin") and e.get("value")
                        ),
                        None,
                    ) or text.strip()
                    if candidate:
                        events.append(SlotSet("destination", candidate))

        # "berlin to delhi": pass Delhi to the destination check so the user hears why it is rejected.
        if "origin" in extra and "destination" not in extra and len(text.split()) <= 10:
            match = re.search(r"\bto\s+([A-Za-z][A-Za-z'-]+(?:\s+[A-Za-z][A-Za-z'-]+)?)", text)
            if match:
                words = match.group(1).split()
                if words[0].lower() not in TO_INFINITIVE_VERBS:
                    # Keep two words only if the second is capitalised ("New York" vs "Delhi in October").
                    candidate = words[0] if len(words) == 1 or not words[1][:1].isupper() else " ".join(words)
                    events.append(SlotSet("destination", candidate.title()))
        return events + [FollowupAction("trip_form")]


class ActionHandleProvideIntentOutsideForm(Action):
    """Route provide_budget / provide_dates / provide_destination when no form is open.

    With a finished trip it is a correction ("also lower my budget to 300"). Without
    one it is the start of a new trip.
    """

    def name(self) -> Text:
        return "action_handle_provide_intent_outside_form"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        carbon = finish_carbon_question(dispatcher, tracker)
        if carbon is not None:
            return carbon + [FollowupAction("action_listen")]
        if hotel_question_city(tracker.latest_message.get("text") or ""):
            ActionGetEcoRecommendations().run(dispatcher, tracker, domain)
            return [FollowupAction("action_listen")]
        if tracker.latest_message.get("intent", {}).get("name") == "provide_sustainability_preference":
            if tracker.get_slot("destination"):
                level = parse_priority(tracker.latest_message.get("text") or "")
                if not level:
                    dispatcher.utter_message(
                        text="Tell me if you'd rather rank by lowest carbon, a balance, or best price - or start a new trip to choose again."
                    )
                    return []
                dispatcher.utter_message(text="Got it - re-ranking the stays for that.")
                ActionGetEcoRecommendations()._recommend_for_city(
                    dispatcher, tracker.get_slot("destination"), tracker.get_slot("budget") or 1000, level, load_eco_data()
                )
                return [SlotSet("sustainability_level", level)]
        if tracker.get_slot("destination"):
            # Call the edit action directly and end with a listen. A FollowupAction would lose the rule's
            # end of turn, and the policy could then wipe the value just set.
            events = ActionModifyTripSlot().run(dispatcher, tracker, domain)
            return list(events) + [FollowupAction("action_listen")]
        return [FollowupAction("action_start_trip_from_free_text")]


class ActionReopenSavedTrip(Action):
    """Reopen a trip from the history sidebar (the frontend sends /reopen_trip{...}).

    It has its own action, not the edit one, which reports a diff and said "couldn't tell
    what" when the slots already matched. Reopening always shows the trip.
    """

    def name(self) -> Text:
        return "action_reopen_saved_trip"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        entities = {e.get("entity"): (e.get("value") or "").strip() for e in tracker.latest_message.get("entities", [])}

        origin = next(
            (c for c in SUPPORTED_ORIGIN_CITIES if c.lower() == entities.get("origin", "").lower()),
            entities.get("origin") or None,
        )
        destination = next(
            (c for c in SUPPORTED_DESTINATION_CITIES if c.lower() == entities.get("destination", "").lower()),
            entities.get("destination") or None,
        )
        if not origin or not destination:
            dispatcher.utter_message(text="I couldn't reopen that trip - it's missing an origin or destination.")
            return []

        budget = None
        if entities.get("budget"):
            try:
                budget = float(entities["budget"])
            except ValueError:
                budget = None
        travel_dates = entities.get("dates") or None
        sustainability_level = tracker.get_slot("sustainability_level")

        dispatcher.utter_message(text=f"Here's your saved trip: {origin} → {destination}.")

        eco_data = load_eco_data()
        dispatcher.utter_message(
            json_message={
                "type": "trip_summary",
                "origin": origin,
                "destination": destination,
                "travel_dates": travel_dates,
                "budget": budget,
                "budget_display": format_budget(budget),
                "sustainability_level": sustainability_level,
            }
        )
        show_trip_results(dispatcher, origin, destination, budget, sustainability_level, eco_data)

        return [
            SlotSet("origin", origin),
            SlotSet("destination", destination),
            SlotSet("budget", budget),
            SlotSet("travel_dates", travel_dates),
        ]


class ActionModifyTripSlot(Action):
    """Change the destination, origin, budget or dates after the form has finished.

    A form only asks for empty slots, so without this there would be no way to fix a
    mistake. It reads the entities of the message, checks cities against the supported
    lists, updates the slots and shows the new results.
    """

    def name(self) -> Text:
        return "action_modify_trip_slot"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        entities = tracker.latest_message.get("entities", [])
        raw_text = tracker.latest_message.get("text") or ""

        # With no trip yet, a message that names a whole trip is a new trip, not an edit: start the
        # form so the remaining questions (like "what matters most?") are asked.
        if (
            not tracker.get_slot("origin") and not tracker.get_slot("destination")
            and not tracker.active_loop.get("name") and looks_like_trip_opener(raw_text)
        ):
            return [FollowupAction("action_start_trip_from_free_text")]

        # The tagger sometimes types both cities as "destination" ("leaving from Berlin, not London").
        # A literal "from <city>" in the text is a stronger origin signal: retype that city as origin and
        # drop the city after "not". The LAST "from <city>" wins ("from London, actually from Berlin").
        from_city_matches = list(re.finditer(
            rf"\bfrom\s+({'|'.join(re.escape(c) for c in SUPPORTED_ORIGIN_CITIES)})\b",
            raw_text,
            re.IGNORECASE,
        ))
        from_city_match = from_city_matches[-1] if from_city_matches else None
        if from_city_match:
            from_city = next(c for c in SUPPORTED_ORIGIN_CITIES if c.lower() == from_city_match.group(1).lower())
            not_match = re.search(r"\bnot\s+([A-Za-z]+)", raw_text, re.IGNORECASE)
            rejected_word = not_match.group(1).lower() if not_match else ""
            retyped = []
            for ent in entities:
                val = (ent.get("value") or "").strip()
                if val.lower() == from_city.lower():
                    ent = {**ent, "entity": "origin"}
                elif rejected_word and val.lower() == rejected_word:
                    continue
                retyped.append(ent)
            # Once "from London" fixes the origin, any other origin-tagged entity is the
            # destination ("from London to Amsterdam" could come back with the types swapped).
            entities = [
                {**e, "entity": "destination"}
                if e.get("entity") == "origin" and (e.get("value") or "").strip().lower() != from_city.lower()
                else e
                for e in retyped
            ]

        # A mind-change ("forget Vienna, lets do Prague") can tag both cities with the same type.
        # Keep the last one per type, as the final answer. Only for origin and destination.
        seen_types = set()
        deduped = []
        for ent in reversed(entities):
            et = ent.get("entity")
            if et in ("origin", "destination"):
                if et in seen_types:
                    continue
                seen_types.add(et)
            deduped.append(ent)
        deduped.reverse()
        entities = deduped

        origin = tracker.get_slot("origin")
        destination = tracker.get_slot("destination")
        budget = tracker.get_slot("budget")
        travel_dates = tracker.get_slot("travel_dates")
        sustainability_level = tracker.get_slot("sustainability_level")

        # If the text names 2+ cities, the last is the new answer (see last_mentioned_city). It checks the broad
        # vocabulary, so an uncurated "Prague" is still seen and rejected with a clear message. Skipped when
        # the "from X, not Y" rule fired, because that puts the rejected city last.
        broad_cities = _CITY_MATCHER.vocabulary
        lower_raw = raw_text.lower()
        distinct_mentioned = {c for c in broad_cities if re.search(rf"\b{re.escape(c.lower())}\b", lower_raw)}

        # "make it Rome not Paris" names the rejected city after "not", the reverse of the
        # rule above. If exactly one other city remains, that is the intended one.
        not_city_match = re.search(r"\bnot\s+([A-Za-z]+)", raw_text, re.IGNORECASE)
        rejected_city = None
        if not_city_match:
            rejected_word = not_city_match.group(1).lower()
            rejected_city = next((c for c in distinct_mentioned if c.lower() == rejected_word), None)

        last_city = None
        if len(distinct_mentioned) >= 2 and not from_city_match:
            remaining = distinct_mentioned - ({rejected_city} if rejected_city else set())
            if rejected_city and len(remaining) == 1:
                last_city = next(iter(remaining))
            else:
                last_city = last_mentioned_city(raw_text, broad_cities)

        destination_override = None
        origin_override = None
        if last_city:
            # Skip if a tagged entity already points at that city: overriding a different entity would swap one
            # wrong value for another.
            already_correct = any(
                (e.get("value") or "").strip().lower() == last_city.lower() for e in entities
            )
            if not already_correct:
                # If the rejected city is the current value of one slot, that slot is the one changing, whatever type
                # the tagger gave it. Drop entities holding the rejected city and add a correctly typed one.
                target_slot = None
                if rejected_city and destination and rejected_city.lower() == destination.strip().lower():
                    target_slot = "destination"
                elif rejected_city and origin and rejected_city.lower() == origin.strip().lower():
                    target_slot = "origin"

                if target_slot:
                    entities = [
                        e for e in entities
                        if (e.get("value") or "").strip().lower() != rejected_city.lower()
                    ]
                    entities.append({"entity": target_slot, "value": last_city})
                    if target_slot == "destination":
                        destination_override = last_city
                    else:
                        origin_override = last_city
                else:
                    destination_override = last_city
                    origin_override = last_city

        same_pair = re.search(r"\b([A-Za-z]+)\s+to\s+\1\b", raw_text, re.IGNORECASE)
        if same_pair and same_pair.group(1).lower() in {c.lower() for c in SUPPORTED_DESTINATION_CITIES}:
            city = same_pair.group(1).title()
            dispatcher.utter_message(text=same_city_text(city))
            if tracker.active_loop.get("name") == "trip_form":
                return [FollowupAction("trip_form")]
            if not tracker.get_slot("origin") and not tracker.get_slot("destination"):
                # No trip yet: carry on by asking the first question.
                return [FollowupAction("trip_form")]
            return [FollowupAction("action_listen")]

        events = []
        changed = {}
        rejected = {}

        for ent in entities:
            value = (ent.get("value") or "").strip()
            if ent.get("entity") == "destination":
                value = destination_override or value
                match = next((c for c in SUPPORTED_DESTINATION_CITIES if c.lower() == value.lower()), None)
                if match and match != destination:
                    destination = match
                    events.append(SlotSet("destination", match))
                    changed["destination"] = match
                elif not match and value:
                    rejected["destination"] = value
            elif ent.get("entity") == "origin":
                value = origin_override or value
                match = next((c for c in SUPPORTED_ORIGIN_CITIES if c.lower() == value.lower()), None)
                if not match and value:
                    # A departure city needs no hotel data, so any real city works (as in the form).
                    kind, info = classify_place(value)
                    if kind == "city" and info[2].strip().lower() == value.lower():
                        match = info[2]
                if match and match != origin:
                    origin = match
                    events.append(SlotSet("origin", match))
                    changed["origin"] = match
                elif not match and value:
                    rejected["origin"] = value
            elif ent.get("entity") == "budget":
                try:
                    new_budget = float(value)
                    if new_budget > 0 and new_budget != budget:
                        budget = new_budget
                        events.append(SlotSet("budget", new_budget))
                        changed["budget"] = new_budget
                except ValueError:
                    pass
            elif ent.get("entity") == "dates":
                # A bare 3-5 digit number tagged as dates is probably a budget follow-up
                # ("250" after "lower my budget to 300"), so do not overwrite the dates.
                if value and re.fullmatch(r"\d{3,5}", value.strip()):
                    try:
                        new_budget = float(value)
                        if new_budget > 0 and new_budget != budget:
                            budget = new_budget
                            events.append(SlotSet("budget", new_budget))
                            changed["budget"] = new_budget
                    except ValueError:
                        pass
                # Dates are free text, so any non-empty value is accepted, as in the form.
                elif value and (extract_date_phrase(raw_text) or clean_date_text(value)) != travel_dates:
                    # Prefer the phrase from the text: the tagger gave "to 5th of" for "3rd to 5th of November".
                    value = extract_date_phrase(raw_text) or clean_date_text(value)
                    travel_dates = value
                    events.append(SlotSet("travel_dates", value))
                    changed["travel_dates"] = value

        # "actually I meant Paris to Vienna": the tagger marks both as destination and the
        # de-dup keeps one. Trust the text: X is the origin, Y the destination.
        pair_match = re.search(
            rf"\b({'|'.join(re.escape(c) for c in SUPPORTED_ORIGIN_CITIES)})\s+to\s+({'|'.join(re.escape(c) for c in SUPPORTED_DESTINATION_CITIES)})\b",
            raw_text, re.IGNORECASE,
        )
        if pair_match:
            pair_origin = next(c for c in SUPPORTED_ORIGIN_CITIES if c.lower() == pair_match.group(1).lower())
            pair_dest = next(c for c in SUPPORTED_DESTINATION_CITIES if c.lower() == pair_match.group(2).lower())
            if pair_origin.lower() != pair_dest.lower():
                events = [e for e in events if not (isinstance(e, dict) and e.get("name") in ("origin", "destination"))]
                for slot_name, city, previous in (("origin", pair_origin, tracker.get_slot("origin")), ("destination", pair_dest, tracker.get_slot("destination"))):
                    changed.pop(slot_name, None)
                    rejected.pop(slot_name, None)
                    if city != previous:
                        events.append(SlotSet(slot_name, city))
                        changed[slot_name] = city
                origin, destination = pair_origin, pair_dest

        # Text safety net for dates. Entity tagging can change between trainings, and a date
        # may end up inside a neighbouring entity, so no "dates" entity appears at all.
        if "travel_dates" not in changed:
            phrase = extract_date_phrase(raw_text)
            if phrase and phrase != travel_dates:
                travel_dates = phrase
                events.append(SlotSet("travel_dates", phrase))
                changed["travel_dates"] = phrase

        if not changed and not rejected:
            # The tagger only knows words from training, so "Tokyo" is invisible to it. Scan for "... to <word>"
            # so an unsupported city still gets a specific rejection, not the generic one.
            raw_text = tracker.latest_message.get("text") or ""
            lower_text = raw_text.lower()
            to_idx = lower_text.find(" to ")
            if to_idx != -1:
                tail_words = raw_text[to_idx + 4:].strip().rstrip(".!?").split()
                candidate = tail_words[0] if tail_words else ""
                is_origin_change = "origin" in lower_text and "destination" not in lower_text
                cities = SUPPORTED_ORIGIN_CITIES if is_origin_change else SUPPORTED_DESTINATION_CITIES
                slot_name = "origin" if is_origin_change else "destination"
                match = next((c for c in cities if c.lower() == candidate.lower()), None)
                if match:
                    events.append(SlotSet(slot_name, match))
                    changed[slot_name] = match
                elif candidate:
                    rejected[slot_name] = candidate

        if not changed:
            if rejected:
                # A city was found but is not supported: say so, so it does not look like nothing was understood.
                details = ", ".join(f"'{v}' isn't a supported {k}" for k, v in rejected.items())
                supported = ", ".join(SUPPORTED_DESTINATION_CITIES if "destination" in rejected else SUPPORTED_ORIGIN_CITIES)
                dispatcher.utter_message(text=f"{details}. Supported cities: {supported}.")
            elif "budget" in (tracker.latest_message.get("text") or "").lower():
                dispatcher.utter_message(
                    text="I couldn't read that as a budget - try e.g. \"change my budget to 900\"."
                )
            else:
                dispatcher.utter_message(
                    text=(
                        "I heard you want to change something, but couldn't tell what — try e.g. "
                        "\"change destination to Amsterdam\" or \"actually my budget is 900\"."
                    )
                )
            # Go back into the form explicitly. A bare [] could let the policy wipe a valid origin and destination.
            if tracker.active_loop.get("name") == "trip_form":
                return [FollowupAction("trip_form")]
            return []

        new_origin = changed.get("origin") or tracker.get_slot("origin")
        new_destination = changed.get("destination") or tracker.get_slot("destination")
        if new_origin and new_destination and new_origin.lower() == new_destination.lower():
            dispatcher.utter_message(
                text=f"That would make {new_origin} both your start and your destination, so I've left the trip as it was. Pick a different city?",
            )
            if tracker.active_loop.get("name") == "trip_form":
                return [FollowupAction("trip_form")]
            return []

        change_desc = ", ".join(
            f"{k.replace('_', ' ')} to {'be ' if k == 'travel_dates' and str(v).lower().startswith('in ') else ''}{v}"
            for k, v in changed.items()
        )
        dispatcher.utter_message(text=f"Updated: {change_desc}.")

        eco_data = load_eco_data()

        dispatcher.utter_message(
            json_message={
                "type": "trip_summary",
                "origin": origin,
                "destination": destination,
                "travel_dates": travel_dates,
                "budget": budget,
                "budget_display": format_budget(budget),
                "sustainability_level": sustainability_level,
            }
        )

        # The Back button can reach this while the form is still collecting slots. Then
        # only update the slot and hand back to the form; showing results before the
        # trip is complete would be premature.
        is_form_active = tracker.active_loop.get("name") == "trip_form"
        if is_form_active:
            events.append(FollowupAction("trip_form"))
            return events

        if origin and destination:
            show_trip_results(dispatcher, origin, destination, budget, sustainability_level, eco_data)
        else:
            # No full trip yet (e.g. "change destination to Rome" after a refresh): the
            # card would say "None -> Rome", so start the form and ask for the rest.
            events.append(FollowupAction("trip_form"))

        return events
