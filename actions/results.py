"""Actions that show trip results: routes, offsets, hotels, activities and summaries."""

import re
from typing import Any, Dict, List, Text

from rasa_sdk import Action, Tracker
from rasa_sdk.events import FollowupAction, SlotSet
from rasa_sdk.executor import CollectingDispatcher

import handover_store

from .carbon_question import answer_carbon_question, finish_carbon_question
from .config import (
    OPENTRIPMAP_API_KEY,
    PLAN_TRIP_BUTTONS,
    SUPPORTED_DESTINATION_CITIES,
    UNLIMITED_BUDGET,
    format_budget,
    load_eco_data,
    trip_stops,
)
from .local_transport import prefetch_public_transport
from .places import find_origin_destination_in_text, looks_like_trip_opener
from .route_modes import available_modes, region_of
from .services import (
    calculate_carbon_offline,
    calculate_carbon_with_climatiq,
    estimate_distance_km,
    search_activities,
    search_flights,
)


def rank_hotels(hotels: List[Dict[str, Any]], budget, sustainability_level: Text):
    """Top 3 hotel cards, plus the cheapest hotel when none fits the budget (otherwise None).

    A hotel whose nightly price is above the whole trip budget can never fit, however
    green it is, so those are dropped first. Then the score rewards a high eco rating and a
    low price, with sustainability weighted more when the user says it matters.
    """
    affordable = [h for h in hotels if h["price_per_night"] <= budget]
    cheapest_over_budget = None
    if not affordable:
        cheapest_over_budget = min(hotels, key=lambda h: h["price_per_night"])
        affordable = [cheapest_over_budget]

    preference_weight = {"low": 0.2, "medium": 0.5, "high": 0.8}.get(sustainability_level or "high", 0.5)
    price_weight = 1 - preference_weight
    scored: List[Dict[str, Any]] = []
    for hotel in affordable:
        price_score = max(0.0, 1 - (hotel["price_per_night"] / max(budget, 1)))
        eco_score = hotel["eco_rating"] / 5
        overall_score = (eco_score * preference_weight) + (price_score * price_weight)
        scored.append({**hotel, "score": round(overall_score, 2)})
    scored.sort(key=lambda h: h["score"], reverse=True)

    # Same low / medium / high wording as the carbon results, so one set of badges fits both.
    cards = [
        {
            "name": hotel["name"],
            "certification": hotel["certification"],
            "price_per_night": hotel["price_per_night"],
            "eco_rating": hotel["eco_rating"],
            "impact": "low" if hotel["eco_rating"] >= 4 else ("medium" if hotel["eco_rating"] >= 3 else "high"),
        }
        for hotel in scored[:3]
    ]
    return cards, cheapest_over_budget


def send_hotel_cards(dispatcher: CollectingDispatcher, destination: Text, cards: List[Dict[str, Any]]) -> None:
    dispatcher.utter_message(
        text=f"Eco-friendly stays in {destination}:",
        json_message={
            "type": "hotel_cards",
            "destination": destination,
            "hotels": cards,
            "disclaimer": "Certifications are self-reported, not independently verified.",
        },
    )


def send_route_card(dispatcher: CollectingDispatcher, text: Text, origin: Text, destination: Text, options: Dict[str, Any], buttons=None) -> None:
    # unavailable_note is only in the card below, which is in the same live region, so it is announced too.
    dispatcher.utter_message(
        text=text,
        buttons=buttons,
        json_message={
            "type": "route_options",
            "origin": origin,
            "destination": destination,
            "distance_km": options["distance_km"],
            "rows": options["rows"],
            "recommended_mode": options["recommended_mode"],
            "why_recommended": options["why_recommended"],
            "equivalent_text": options["equivalent_text"],
            "savings_text": options.get("savings_text", ""),
            "unavailable_note": options.get("unavailable_note", ""),
        },
    )


def carbon_category(carbon_kg: float, mode: Text = None) -> Text:
    """Green / amber / red band for the UI.

    Flights have stricter limits. With one shared 50 kg line, a 45.6 kg flight and a
    10.7 kg train on the same route would both be "green", which hides a 4x gap.
    """
    if mode == "flight":
        if carbon_kg < 20:
            return "green"
        if carbon_kg < 100:
            return "amber"
        return "red"
    if carbon_kg < 50:
        return "green"
    if carbon_kg < 150:
        return "amber"
    return "red"


MODE_VERB = {"train": "taking the train", "car": "driving", "flight": "flying"}
MODE_ALIASES = {"train": "train", "rail": "train", "car": "car", "drive": "car", "flight": "flight", "plane": "flight", "fly": "flight"}
MIN_SAVING_KG, MIN_SAVING_PCT = 5, 15  # smaller gaps are not worth a message


def car_factor(eco_data: Dict[str, Any]) -> float:
    return next(t["typical_emission_factor_kg_per_km"] for t in eco_data["transport_options"] if t["mode"] == "car")


def saving_text(better: Dict[str, Any], worse: Dict[str, Any], eco_data: Dict[str, Any]) -> Text:
    """One line like "Taking the train emits 82% less than flying: about 210 kg CO₂e saved (≈ 1,750 km of driving)." Empty string if the gap is too small to mention."""
    kg = worse["carbon_kg"] - better["carbon_kg"]
    pct = round(100 * kg / worse["carbon_kg"]) if worse["carbon_kg"] else 0
    if kg < MIN_SAVING_KG or pct < MIN_SAVING_PCT:
        return ""
    lead = MODE_VERB[better["mode"]].capitalize()
    text = f"{lead} emits {pct}% less than {MODE_VERB[worse['mode']]}: about {round(kg)} kg CO₂e saved"
    # "Less than driving ... = km of driving" would say the same thing twice.
    if worse["mode"] == "car":
        return text + "."
    return f"{text} (≈ {round(kg / car_factor(eco_data)):,} km of driving)."


def picked_mode(tracker: Tracker):
    """The mode named in the latest message ("I'd rather take the train"), or None."""
    for entity in tracker.latest_message.get("entities", []):
        if entity.get("entity") == "transport_mode":
            return MODE_ALIASES.get(str(entity.get("value", "")).strip().lower())
    return None


def two_stop_rows(tracker: Tracker, eco_data: Dict[str, Any]):
    """Route rows for a single-leg trip, or None for a multi-city trip or no trip."""
    stops = trip_stops(tracker)
    if len(stops) != 2:
        return None
    return build_route_options(
        stops[0], stops[1], tracker.get_slot("budget"), eco_data, tracker.get_slot("sustainability_level") or "high"
    )


PREFERENCE_WEIGHTS = {"medium": (0.5, 0.5), "low": (0.2, 0.8)}  # (carbon weight, price weight)


def pick_recommended(candidates: List[Dict[str, Any]], sustainability_level: Text, budget) -> Dict[str, Any]:
    """The recommended row.

    "high" (the default, "lowest carbon") always picks the lowest-carbon row - no blending needed.
    "medium" and "low" blend carbon and price instead, the same idea as rank_hotels. Only flight
    ever has a real price (Climatiq/Travelpayouts have no free data for train or car), so a row
    with no price gets a neutral 0.5 - we don't know if it's cheap, so we don't guess.
    """
    if sustainability_level not in PREFERENCE_WEIGHTS or len(candidates) < 2:
        return min(candidates, key=lambda r: r["carbon_kg"])
    carbon_weight, price_weight = PREFERENCE_WEIGHTS[sustainability_level]
    worst_carbon = max(r["carbon_kg"] for r in candidates) or 1
    price_base = max(budget or UNLIMITED_BUDGET, 1)

    def score(r):
        carbon_score = 1 - r["carbon_kg"] / worst_carbon
        price_score = 0.5 if r["price_eur"] is None else max(0.0, 1 - r["price_eur"] / price_base)
        return carbon_weight * carbon_score + price_weight * price_score

    return max(candidates, key=score)


def build_route_options(
    origin: Text, destination: Text, budget, eco_data: Dict[str, Any], sustainability_level: Text = "high"
) -> Dict[str, Any]:
    """Compare the realistic modes (train, car, flight) for one route.

    Shared by the main flow and the edit flow so they cannot drift apart. Modes that make no sense
    (a car from Delhi to Berlin) are left out, with a note. Each row says if its figure is "live" or
    "estimated". Only flights get a price, because only they have a real price source.
    """
    distance_km = estimate_distance_km(origin, destination, eco_data)
    modes, unavailable_note = available_modes(origin, destination, region_of(origin), region_of(destination), distance_km)

    rows = []
    for mode in modes:
        live_kg = calculate_carbon_with_climatiq(distance_km, mode)
        if live_kg is not None:
            carbon_kg = round(live_kg, 1)
            source = "live"
        else:
            carbon_kg = calculate_carbon_offline(distance_km, mode, eco_data)
            source = "estimated"
        rows.append({
            "mode": mode,
            "carbon_kg": carbon_kg,
            "category": carbon_category(carbon_kg, mode),
            "source": source,
            "price_eur": None,
            "airline": None,
        })

    flights = search_flights(origin, destination)
    if flights:
        cheapest = min((f for f in flights if f.get("price_eur") is not None), key=lambda f: f["price_eur"], default=None)
        if cheapest:
            for row in rows:
                if row["mode"] == "flight":
                    row["price_eur"] = cheapest["price_eur"]
                    row["airline"] = cheapest["airline"]

    # We have no travel-time data, so a car could "win" on carbon alone for a 30-hour drive. Beyond ~800 km
    # only train and flight are recommended. Beyond ~2500 km train is dropped too, a rough stand-in for "no rail link".
    if distance_km < 800:
        candidates = rows
    elif distance_km < 2500:
        candidates = [r for r in rows if r["mode"] in ("train", "flight")]
    else:
        candidates = [r for r in rows if r["mode"] == "flight"]
    if budget and budget < UNLIMITED_BUDGET:
        within_budget = [r for r in candidates if r["price_eur"] is None or r["price_eur"] <= budget]
        if within_budget:
            candidates = within_budget
    recommended = pick_recommended(candidates, sustainability_level, budget)
    blended = sustainability_level in PREFERENCE_WEIGHTS and len(candidates) > 1

    # Say what really happened: "lowest of the options" is wrong if some modes were excluded.
    if len(rows) == 1:
        why = "The only realistic option for this route"
    elif blended:
        why = "Balances carbon and price" if sustainability_level == "medium" else "Weighted toward the lower price"
        if len(candidates) < len(rows):
            why += " among the realistic options for this distance"
    elif len(candidates) < len(rows):
        why = "The lowest-carbon realistic option for this distance"
    else:
        why = "Lowest CO2e of the options"
    if budget and budget < UNLIMITED_BUDGET and recommended["price_eur"] is not None:
        why += " that fits your budget"
    why += "."

    for row in rows:
        row["recommended"] = row is recommended
    recommended["why"] = why

    # Comparison based on our own car emission factor.
    equivalent_km = round(recommended["carbon_kg"] / car_factor(eco_data))
    equivalent_text = f"≈ driving {equivalent_km} km in an average car"
    highest = max(rows, key=lambda r: r["carbon_kg"])
    savings = saving_text(recommended, highest, eco_data) if highest is not recommended else ""

    return {
        "distance_km": distance_km,
        "rows": rows,
        "recommended_mode": recommended["mode"],
        "why_recommended": why,
        "equivalent_text": equivalent_text,
        "savings_text": savings,
        "unavailable_note": unavailable_note,
    }


def find_greener_alternative(origin: Text, current_destination: Text, eco_data: Dict[str, Any]):
    """The nearest other supported city, if it is under 60% of the current distance."""
    current_distance = estimate_distance_km(origin, current_destination, eco_data)
    alternatives = [
        (city, estimate_distance_km(origin, city, eco_data))
        for city in SUPPORTED_DESTINATION_CITIES
        if city.lower() != current_destination.lower()
    ]
    if not alternatives:
        return None
    nearest_city, nearest_distance = min(alternatives, key=lambda c: c[1])
    if nearest_distance < current_distance * 0.6:
        return nearest_city
    return None


def send_offset_card(dispatcher: CollectingDispatcher, carbon_kg, eco_data: Dict[str, Any]) -> None:
    """Show roughly what offsetting this journey costs, and where.

    Framed as a last step after choosing a lower-carbon route, and the prices are only indicative.
    """
    programs = eco_data.get("offset_programs", {}).get("programs", [])
    if not programs or not carbon_kg:
        return
    tonnes = carbon_kg / 1000
    cards = [
        {
            "name": p["name"],
            "kind": p["kind"],
            "why": p["why"],
            "url": p["url"],
            "approx_cost_eur": round(tonnes * p["approx_eur_per_tonne"], 2),
        }
        for p in programs
    ]
    # The kg figure and "last resort" framing are already the card's own heading below -
    # this text only adds what the card doesn't say: choose the lower-carbon route first.
    dispatcher.utter_message(
        text="Choosing the lower-carbon route first is always better - offsetting is only a last resort, for what's left:",
        json_message={
            "type": "offset_card",
            "carbon_kg": carbon_kg,
            "programs": cards,
            "disclaimer": (
                "Indicative prices, not quotes - check each provider before paying. Offsets reduce, "
                "not erase, travel impact; we have no affiliation with these organisations."
            ),
        },
    )


class ActionShowRouteOptions(Action):
    """Show the route comparison, and suggest a greener destination if the pick is still red."""

    def name(self) -> Text:
        return "action_show_route_options"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        destination = tracker.get_slot("destination")
        latest = tracker.latest_message.get("text") or ""
        handled = finish_carbon_question(dispatcher, tracker) or answer_carbon_question(dispatcher, tracker)
        if handled is not None:
            return handled
        if not destination:
            # No trip yet, but the text names trip facts or a supported city: the intent was misread, so plan it.
            _, lone_city = find_origin_destination_in_text(latest, prefer="destination")
            if looks_like_trip_opener(latest) or lone_city:
                return [FollowupAction("action_start_trip_from_free_text")]
        if not destination:
            dispatcher.utter_message(
                text="No trip to compare yet — want to plan one?",
                buttons=PLAN_TRIP_BUTTONS,
            )
            return []
        budget = tracker.get_slot("budget")
        sustainability_level = tracker.get_slot("sustainability_level") or "high"
        eco_data = load_eco_data()
        stops = trip_stops(tracker)

        if len(stops) > 2:
            return self._show_itinerary(dispatcher, stops, budget, sustainability_level, eco_data)

        origin = tracker.get_slot("origin")
        if not origin:
            # Never assume a start city: the figures would be for somebody else's trip.
            dispatcher.utter_message(text=f"Which city would you leave from to get to {destination}?")
            return [SlotSet("carbon_question", f"to:{destination}")]
        options = build_route_options(origin, destination, budget, eco_data, sustainability_level)
        recommended_row = next(r for r in options["rows"] if r["recommended"])

        buttons = None
        if recommended_row["category"] == "red":
            alt = find_greener_alternative(origin, destination, eco_data)
            if alt:
                buttons = [{
                    "title": f"Compare {alt} instead",
                    "payload": '/modify_trip_slot{"destination": "' + alt + '"}',
                }]

        # The price note is in the text too, so "what is the cheapest?" gets an honest answer.
        send_route_card(
            dispatcher,
            f"Your route: {origin} → {destination}. Ticket prices are only available for flight; train/car show carbon estimates only.",
            origin, destination, options, buttons,
        )
        # Offered even for green routes, framed as a last step.
        send_offset_card(dispatcher, recommended_row["carbon_kg"], eco_data)
        events = [SlotSet("carbon_category", recommended_row["category"])]
        if tracker.latest_message.get("intent", {}).get("name") == "request_transport_mode":
            events += self._react_to_pick(dispatcher, tracker, options, eco_data)
        return events

    def _react_to_pick(self, dispatcher: CollectingDispatcher, tracker: Tracker, options: Dict[str, Any], eco_data: Dict[str, Any]):
        """The user named a mode. If a clearly lower-carbon one exists, suggest it once per trip and count the outcome."""
        rows = {r["mode"]: r for r in options["rows"]}
        picked, best = rows.get(picked_mode(tracker)), next(r for r in options["rows"] if r["recommended"])
        if not picked or len(rows) < 2 or tracker.get_slot("mode_choice_logged"):
            return []
        nudged_from = tracker.get_slot("nudged_from")
        if picked is best:
            if nudged_from in rows:
                saved = rows[nudged_from]["carbon_kg"] - best["carbon_kg"]
                handover_store.bump_impact("nudge_accepted", saved)
            else:
                handover_store.bump_impact("chose_greener")
            text = saving_text(best, max(rows.values(), key=lambda r: r["carbon_kg"]), eco_data)
            dispatcher.utter_message(text=f"Good pick. {text}".strip())
            return [SlotSet("mode_choice_logged", True), SlotSet("nudged_from", None)]
        suggestion = saving_text(best, picked, eco_data)
        if nudged_from or not suggestion:
            return []
        handover_store.bump_impact("nudge_shown")
        dispatcher.utter_message(
            text=f"{suggestion} It may take longer, so the choice is yours. Switch?",
            buttons=[
                {"title": f"Switch to {best['mode']}", "payload": '/confirm_transport_choice{"transport_mode": "' + best["mode"] + '"}'},
                {"title": f"Keep {picked['mode']}", "payload": '/confirm_transport_choice{"transport_mode": "' + picked["mode"] + '"}'},
            ],
        )
        return [SlotSet("nudged_from", picked["mode"])]

    def _show_itinerary(
        self, dispatcher: CollectingDispatcher, stops: List[Text], budget, sustainability_level: Text, eco_data: Dict[str, Any]
    ):
        """Multi-city trip: one route card per leg, then the total. No "compare X instead" button."""
        total_carbon = 0.0
        for i in range(len(stops) - 1):
            leg_origin, leg_destination = stops[i], stops[i + 1]
            options = build_route_options(leg_origin, leg_destination, budget, eco_data, sustainability_level)
            recommended_row = next(r for r in options["rows"] if r["recommended"])
            total_carbon += recommended_row["carbon_kg"]
            send_route_card(
                dispatcher,
                f"Leg {i + 1}: {leg_origin} → {leg_destination}. Ticket prices are only available for "
                "flight; train/car show carbon estimates only.",
                leg_origin, leg_destination, options,
            )

        total_carbon = round(total_carbon, 1)
        category = carbon_category(total_carbon)
        dispatcher.utter_message(
            text=f"Total for this {len(stops) - 1}-leg itinerary: {total_carbon} kg CO2e across the recommended option for each leg."
        )
        send_offset_card(dispatcher, total_carbon, eco_data)
        return [SlotSet("carbon_category", category)]


class ActionConfirmTransportChoice(Action):
    """The user answered the "switch to a lower-carbon mode?" suggestion with one of its two buttons."""

    def name(self) -> Text:
        return "action_confirm_transport_choice"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        old = tracker.get_slot("nudged_from")
        new = picked_mode(tracker)
        options = two_stop_rows(tracker, load_eco_data())
        rows = {r["mode"]: r for r in options["rows"]} if options else {}
        if not old or old not in rows or new not in rows or tracker.get_slot("mode_choice_logged"):
            dispatcher.utter_message(text="Noted.")
            return []
        if new == old:
            handover_store.bump_impact("nudge_declined")
            dispatcher.utter_message(text=f"No problem, {MODE_VERB[old]} it is. Offsetting (above) is the next best step.")
        else:
            handover_store.bump_impact("nudge_accepted", rows[old]["carbon_kg"] - rows[new]["carbon_kg"])
            dispatcher.utter_message(text=f"Good call. {saving_text(rows[new], rows[old], load_eco_data())}")
        return [SlotSet("mode_choice_logged", True), SlotSet("nudged_from", None)]


class ActionRecordImpactFeedback(Action):
    """Count the answer to "did this comparison change your plan?" - just a number, nothing that identifies the user."""

    def name(self) -> Text:
        return "action_record_impact_feedback"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        answer = tracker.latest_message.get("intent", {}).get("name", "").replace("impact_", "feedback_")
        handover_store.bump_impact(answer)
        dispatcher.utter_message(text="Thanks, that helps us see whether the comparison is useful.")
        return []


class ActionShowCarbonOffsets(Action):
    """Answer "how can I offset this?" for the current trip."""

    def name(self) -> Text:
        return "action_show_carbon_offsets"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        destination, origin = tracker.get_slot("destination"), tracker.get_slot("origin")
        if not destination or not origin:
            # "carbon neutral business trip from Paris to Berlin..." sounds like an
            # offset question, but it names a trip, so plan it.
            if looks_like_trip_opener(tracker.latest_message.get("text") or ""):
                return [FollowupAction("action_start_trip_from_free_text")]
            dispatcher.utter_message(
                text=(
                    "Carbon offsets fund projects that cut emissions elsewhere to balance a journey's footprint. "
                    "They work best as a last step after choosing the lowest-carbon route. "
                    "Plan a trip and I'll show what offsetting it would roughly cost."
                ),
                buttons=PLAN_TRIP_BUTTONS,
            )
            return []
        eco_data = load_eco_data()
        options = build_route_options(
            origin, destination, tracker.get_slot("budget"), eco_data, tracker.get_slot("sustainability_level") or "high"
        )
        recommended = next(r for r in options["rows"] if r["recommended"])
        send_offset_card(dispatcher, recommended["carbon_kg"], eco_data)
        return []


HOTEL_WORDS = re.compile(r"\b(hotels?|stays?|accommodations?|hostels?|where to sleep|lodging)\b", re.IGNORECASE)


def hotel_question_city(text):
    """The supported city a "hotels in <city>" question is about, else None."""
    if not text or not HOTEL_WORDS.search(text):
        return None
    _, city = find_origin_destination_in_text(text, prefer="destination")
    return city


METHODOLOGY_CUES = re.compile(
    r"calculat|accura|source|estimat|verif|certif|reliab|trust|formula|exact|measur|methodolog|audit|come from|based on|greenwash|data",
    re.IGNORECASE,
)


class ActionExplainCarbonMethodology(Action):
    """Explain how the numbers were produced (live or estimated, and the hotel disclaimer)."""

    def name(self) -> Text:
        return "action_explain_carbon_methodology"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        origin = tracker.get_slot("origin")
        destination = tracker.get_slot("destination")
        latest = tracker.latest_message.get("text") or ""
        if not destination and not METHODOLOGY_CUES.search(latest):
            # No sign of a real question but there are trip facts: the classifier got it wrong.
            _, lone_city = find_origin_destination_in_text(latest, prefer="destination")
            if looks_like_trip_opener(latest) or lone_city:
                return [FollowupAction("action_start_trip_from_free_text")]
        if not destination or not origin:
            dispatcher.utter_message(
                text=(
                    "Once you've got a route: train/car figures come from our own documented "
                    "estimate formula (distance x an emissions-per-km factor for that mode), and flight "
                    "figures use a live pricing/emissions source when available, our own estimate "
                    "otherwise - each option is labelled which. None of these are exact measurements of "
                    "your specific journey. Flight is also the only mode with real ticket pricing - "
                    "train/car only ever show carbon estimates, never a price."
                )
            )
            # A long message may hide a trip request behind the question, so offer to plan.
            latest_text = tracker.latest_message.get("text") or ""
            if not tracker.active_loop.get("name") and len(latest_text.split()) > 8:
                dispatcher.utter_message(
                    text="Also — want to start planning a trip?",
                    buttons=PLAN_TRIP_BUTTONS,
                )
            return []

        eco_data = load_eco_data()
        options = build_route_options(
            origin, destination, tracker.get_slot("budget"), eco_data, tracker.get_slot("sustainability_level") or "high"
        )
        recommended = next((r for r in options["rows"] if r["recommended"]), None)
        source_note = (
            "a live, third-party emissions source (Climatiq)"
            if recommended and recommended["source"] == "live"
            else "our own documented estimate formula (distance x an emissions factor per mode) - not a live measurement"
        )
        dispatcher.utter_message(
            text=(
                f"For {origin} → {destination}, the {recommended['mode']} figure ({recommended['carbon_kg']} kg CO2e) "
                f"comes from {source_note}. The distance itself is a straight-line estimate, not the actual "
                "road/rail/flight path, so real-world numbers will differ. Hotel eco-certifications shown "
                "earlier are self-reported by the properties themselves, not independently audited by us. "
                "On price: flight is the only mode with real ticket pricing (via a live source); "
                "train/car only ever show carbon estimates, since no free pricing data exists for "
                "those in this demo - that's why you won't see a price next to them."
            )
        )
        return []


class ActionGetEcoRecommendations(Action):
    """Rank hotels for the destination with a simple weighted score."""

    def name(self) -> Text:
        return "action_get_eco_recommendations"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        asked_city = hotel_question_city(tracker.latest_message.get("text") or "")
        destination = (asked_city or tracker.get_slot("destination") or "").strip()
        if not destination and looks_like_trip_opener(tracker.latest_message.get("text") or ""):
            return [FollowupAction("action_start_trip_from_free_text")]
        if not destination:
            # "what hotels do you recommend in Lisbon": answer without touching the trip slots.
            _, named_city = find_origin_destination_in_text(tracker.latest_message.get("text") or "", prefer="destination")
            destination = named_city or ""
        if not destination:
            # Never stay silent: a wrong policy prediction can land here with no destination.
            dispatcher.utter_message(
                text="No trip to recommend hotels for yet — want to plan one?",
                buttons=PLAN_TRIP_BUTTONS,
            )
            return []
        budget = tracker.get_slot("budget") or 1000
        sustainability_level = tracker.get_slot("sustainability_level") or "high"
        eco_data = load_eco_data()

        # Multi-city trip (and not a "hotels in X" question): one hotel message per destination.
        stops = trip_stops(tracker)
        if not asked_city and len(stops) > 2:
            for city in stops[1:]:
                self._recommend_for_city(dispatcher, city, budget, sustainability_level, eco_data)
            return []

        self._recommend_for_city(dispatcher, destination, budget, sustainability_level, eco_data)
        # A hotel question ends the turn; inside the trip chain the rules go on.
        return [FollowupAction("action_listen")] if asked_city else []

    def _recommend_for_city(self, dispatcher: CollectingDispatcher, destination: Text, budget, sustainability_level: Text, eco_data: Dict[str, Any]) -> None:
        hotels = [h for h in eco_data["eco_hotels"] if h["city"].lower() == destination.lower()]

        if not hotels:
            dispatcher.utter_message(
                text=(
                    f"I don't have curated eco-hotel data for {destination} yet in this demo dataset, "
                    "but I can still estimate your trip's carbon footprint."
                )
            )
            return

        cards, cheapest_over_budget = rank_hotels(hotels, budget, sustainability_level)
        if cheapest_over_budget:
            dispatcher.utter_message(
                text=f"Cheapest in {destination} is €{cheapest_over_budget['price_per_night']}/night — above your €{budget:.0f} budget."
            )
        send_hotel_cards(dispatcher, destination, cards)


class ActionGetActivities(Action):
    """Suggest low-impact cultural activities near the destination (OpenTripMap)."""

    def name(self) -> Text:
        return "action_get_activities"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        destination = (tracker.get_slot("destination") or "").strip()
        if not destination:
            # Never stay silent, even on a wrong prediction.
            dispatcher.utter_message(
                text="No trip to suggest activities for yet — want to plan one?",
                buttons=PLAN_TRIP_BUTTONS,
            )
            return []

        # Multi-city trip: activities for every destination, not only the first.
        stops = trip_stops(tracker)
        cities = stops[1:] if len(stops) > 2 else [destination]
        for city in cities:
            self._activities_for_city(dispatcher, city)
        return []

    def _activities_for_city(self, dispatcher: CollectingDispatcher, destination: Text) -> None:
        activities = search_activities(destination)

        if not activities:
            # Say why there is nothing, so the gap does not look like a bug.
            reason = "no data source configured" if not OPENTRIPMAP_API_KEY else "nothing found nearby"
            dispatcher.utter_message(text=f"No activity suggestions for {destination} ({reason}).")
            return

        dispatcher.utter_message(
            text=f"Low-impact experiences in {destination}:",
            json_message={"type": "activity_cards", "destination": destination, "activities": activities},
        )


class ActionConfirmTripDetails(Action):
    """One-line confirmation, built in code so an unlimited budget reads "no strict limit", not "100000"."""

    def name(self) -> Text:
        return "action_confirm_trip_details"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        stops = trip_stops(tracker)
        travel_dates = tracker.get_slot("travel_dates")
        budget = tracker.get_slot("budget")
        date_clause = f"{'' if str(travel_dates).lower().startswith('in ') else 'for '}{travel_dates}"
        # "from X to Y" would drop the extra stops of a multi-city trip, so list them all.
        if len(stops) > 2:
            route_clause = f"for this itinerary: {' → '.join(stops)}"
        else:
            route_clause = f"from {stops[0]} to {stops[1]}"
        dispatcher.utter_message(
            text=f"Thanks! I'll look for lower-carbon options {route_clause} {date_clause}, with {format_budget(budget)} budget."
        )
        return []


class ActionShowTripSummary(Action):
    """Send the trip slots as data for the frontend's summary panel."""

    def name(self) -> Text:
        return "action_show_trip_summary"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        dispatcher.utter_message(
            json_message={
                "type": "trip_summary",
                "origin": tracker.get_slot("origin"),
                "destination": tracker.get_slot("destination"),
                "travel_dates": tracker.get_slot("travel_dates"),
                "budget": tracker.get_slot("budget"),
                "budget_display": format_budget(tracker.get_slot("budget")),
                "sustainability_level": tracker.get_slot("sustainability_level"),
            }
        )
        return []


# Things a person handles better than a bot. Any match makes us offer a human advisor.
COMPLEXITY_CUES = {
    "accessibility needs": r"wheelchair|accessib|mobility|disabilit|disabled|step[- ]free|blind|deaf|hearing impair|special needs",
    "a group or family": r"group of \d|large group|family of \d|with (?:my |our )?(?:kids|children|toddler|baby|infant)|school trip|tour group",
    "visa or entry rules": r"\bvisa|passport|immigration|entry requirement",
    "medical or dietary needs": r"allerg|medical|medication|dietary|vegan|halal|kosher|gluten|pregnan",
    "a special event": r"wedding|honeymoon|conference|corporate|company trip|retreat",
}


PLAN_TRIP_AGAIN_BUTTONS = [{"title": "Plan another trip", "payload": "/plan_trip"}]
IMPACT_FEEDBACK_BUTTONS = [
    {"title": "Yes", "payload": "/impact_yes"},
    {"title": "A bit", "payload": "/impact_somewhat"},
    {"title": "No", "payload": "/impact_no"},
]


def complexity_reasons(tracker: Tracker) -> List[Text]:
    """Why this trip may need a human: many destinations, or the user mentioned one of the cues above."""
    reasons = []
    if len(trip_stops(tracker)) - 1 >= 3:
        reasons.append("3 or more destinations")
    user_text = " ".join(e.get("text") or "" for e in tracker.events if e.get("event") == "user")
    for label, pattern in COMPLEXITY_CUES.items():
        if re.search(pattern, user_text, re.IGNORECASE):
            reasons.append(label)
    return reasons


class ActionShowNextSteps(Action):
    """Offer a tappable next step once a trip is planned, and a human advisor if the trip looks complex."""

    def name(self) -> Text:
        return "action_show_next_steps"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        # A "Getting around" button for the destination; the lookup starts now, so it is usually cached
        # by the time the button is tapped.
        destination = tracker.get_slot("destination")
        around = []
        if destination:
            prefetch_public_transport(destination)
            around = [{"title": f"Getting around in {destination}", "payload": '/ask_public_transport{"destination": "' + destination + '"}'}]
        # Asked once per trip, and only after a route comparison was shown. It comes first, so the
        # buttons below stay live while it is answered.
        events = []
        if tracker.get_slot("carbon_category") and not tracker.get_slot("impact_asked"):
            dispatcher.utter_message(text="Quick question: did this comparison change your plan?", buttons=IMPACT_FEEDBACK_BUTTONS)
            events.append(SlotSet("impact_asked", True))
        reasons = complexity_reasons(tracker)
        if reasons:
            dispatcher.utter_message(
                text=(
                    f"This looks like a complex trip ({'; '.join(reasons)}). A human travel advisor can check "
                    "details like that - want me to pass your trip on?"
                ),
                buttons=[{"title": "Talk to a human advisor", "payload": "/request_human_advisor"}] + around + PLAN_TRIP_AGAIN_BUTTONS,
            )
            return events
        dispatcher.utter_message(
            text="Anything else I can help with?",
            # No "Talk to a human" here: the top bar already has one.
            buttons=around + PLAN_TRIP_AGAIN_BUTTONS,
        )
        return events


def show_trip_results(
    dispatcher: CollectingDispatcher,
    origin: Text,
    destination: Text,
    budget,
    sustainability_level: Text,
    eco_data: Dict[str, Any],
) -> None:
    """Hotel and route cards for a destination, shared by the edit flow and the saved-trip reopen."""
    hotels = [h for h in eco_data["eco_hotels"] if h["city"].lower() == destination.lower()]
    if hotels:
        cards, _ = rank_hotels(hotels, budget or 1000, sustainability_level)
        send_hotel_cards(dispatcher, destination, cards)

    options = build_route_options(origin, destination, budget, eco_data, sustainability_level or "high")
    send_route_card(
        dispatcher,
        f"Your route: {origin} → {destination}. Ticket prices are only available for flight; train/car show carbon estimates only.",
        origin, destination, options,
    )
    recommended = next(r for r in options["rows"] if r["recommended"])
    send_offset_card(dispatcher, recommended["carbon_kg"], eco_data)
