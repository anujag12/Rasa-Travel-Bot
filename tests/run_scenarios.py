"""End-to-end scenario tests + latency measurement against a RUNNING bot.

Drives the same REST endpoint the web frontend uses, so it exercises the
whole stack (NLU -> Core -> action server -> external APIs). Each scenario
is a scripted conversation with assertions on what the bot said; every
turn's response time is recorded to check the brief's "under three seconds"
requirement. A short concurrency test then repeats a full trip from many
simulated users at once (the brief's "varying user loads" requirement).

Run right after starting the action server (cold API cache) for the honest
worst case; repeat runs are faster because lookups are cached.

Usage (Rasa on :5005, action server on :5055):
    venv/bin/python tests/run_scenarios.py
Writes results_e2e/scenario_report.json and results_e2e/scenario_report.md.
"""
import json
import statistics
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib import request

URL = "http://localhost:5005/webhooks/rest/webhook"
OUT = Path(__file__).resolve().parent.parent / "results_e2e"


def say(sender, text):
    """One user turn -> (replies, seconds)."""
    body = json.dumps({"sender": sender, "message": text}).encode()
    req = request.Request(URL, data=body, headers={"Content-Type": "application/json"})
    start = time.perf_counter()
    with request.urlopen(req, timeout=60) as resp:
        replies = json.load(resp)
    return replies, time.perf_counter() - start


def text_of(replies):
    return " ".join(r.get("text", "") for r in replies).lower()


def cards_of(replies):
    return {r["custom"]["type"] for r in replies if isinstance(r.get("custom"), dict)}


def buttons_of(replies):
    return [b["title"] for r in replies for b in r.get("buttons", [])]


def hotels_of(replies):
    """Names of the hotels in the first hotel card, best first."""
    for r in replies:
        card = r.get("custom")
        if isinstance(card, dict) and card.get("type") == "hotel_cards":
            return [h["name"] for h in card["hotels"]]
    return []


def route_modes_of(replies):
    """Modes in the first route card, in display order."""
    for r in replies:
        card = r.get("custom")
        if isinstance(card, dict) and card.get("type") == "route_options":
            return [row["mode"] for row in card["rows"]]
    return []


def savings_of(replies):
    """The saving sentence on the first route card, or ''."""
    for r in replies:
        card = r.get("custom")
        if isinstance(card, dict) and card.get("type") == "route_options":
            return card.get("savings_text", "")
    return ""


def recommended_mode_of(replies):
    """The mode marked 'recommended' on the first route card, or None."""
    for r in replies:
        card = r.get("custom")
        if isinstance(card, dict) and card.get("type") == "route_options":
            return next((row["mode"] for row in card["rows"] if row["recommended"]), None)
    return None


def why_of(replies):
    """The 'why this mode' sentence on the first route card (only in the JSON payload, not the text bubble), or ''."""
    for r in replies:
        card = r.get("custom")
        if isinstance(card, dict) and card.get("type") == "route_options":
            return (card.get("why_recommended") or "").lower()
    return ""


def note_of(replies):
    """The route card's unavailable_note (why a mode was left out), lowercased, or ''."""
    for r in replies:
        card = r.get("custom")
        if isinstance(card, dict) and card.get("type") == "route_options":
            return (card.get("unavailable_note") or "").lower()
    return ""


def was_reset(replies):
    """The bot asked the chat to reset (typed "reset", "clear", ...)."""
    return any(isinstance(r.get("custom"), dict) and r["custom"].get("type") == "chat_reset" for r in replies)


FIRST_TRIP = ["/plan_trip", "{o}", "{d}", "no", "October", "1500"]

# The last trip question ("what matters most?") comes after the budget, so a finished
# trip needs one more answer. "skip" means the default, lowest carbon first.
ASKS_PRIORITY = lambda r: "what matters most" in text_of(r)


# Each step: (user message, description of expectation, predicate(replies)).
SCENARIOS = {
    "Short city break (buttons and typed answers)": [
        ("/greet", "greeting offers Plan a trip", lambda r: "Plan a trip" in buttons_of(r)),
        ("/plan_trip", "asks for origin", lambda r: "travelling from" in text_of(r)),
        ("London", "asks for destination", lambda r: "travel?" in text_of(r)),
        ("Amsterdam", "asks to add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "asks for dates", lambda r: "planning to travel" in text_of(r)),
        ("10 to 14 October", "asks for budget", lambda r: "budget" in text_of(r)),
        ("600", "asks what matters most", ASKS_PRIORITY),
        ("skip", "route + hotels + offset card", lambda r: {"route_options", "hotel_cards", "offset_card"} <= cards_of(r)),
    ],
    "Carbon-neutral business trip (everything in one message)": [
        ("I need a carbon neutral business trip from Paris to Berlin in March, budget 1200 euros",
         "everything given: only the last question is left", ASKS_PRIORITY),
        ("skip", "full trip incl. offset card", lambda r: {"route_options", "offset_card"} <= cards_of(r)),
    ],
    "Eco-tour to a non-curated destination (Kyoto)": [
        ("/plan_trip", "asks origin", lambda r: "travelling from" in text_of(r)),
        ("Berlin", "asks destination", lambda r: "travel?" in text_of(r)),
        ("Kyoto", "accepted with honest 'not curated' note", lambda r: "isn't one of our fully-curated" in text_of(r)),
    ],
    "A country with no curated-city mapping is explained as a region (Kazakhstan)": [
        ("/plan_trip", "asks origin", lambda r: "travelling from" in text_of(r)),
        ("Paris", "asks destination", lambda r: "travel?" in text_of(r)),
        ("Kazakhstan", "explains country/region, destination gets no locate button",
         lambda r: "country or region" in text_of(r) and "📍 Use my location" not in buttons_of(r)),
    ],
    "A country WITH a curated-city mapping offers its real cities (India)": [
        ("/plan_trip", "asks origin", lambda r: "travelling from" in text_of(r)),
        ("Paris", "asks destination", lambda r: "travel?" in text_of(r)),
        ("India", "offers India's own cities, not the generic curated list, no locate button",
         lambda r: "india has a few great options" in text_of(r) and "Mumbai" in buttons_of(r) and "📍 Use my location" not in buttons_of(r)),
    ],
    "The origin question offers 'Use my location' among the city buttons, destination never does": [
        ("/plan_trip", "origin buttons include the locate button",
         lambda r: "travelling from" in text_of(r) and "📍 Use my location" in buttons_of(r)),
        ("London", "destination buttons do not include it", lambda r: "travel?" in text_of(r) and "📍 Use my location" not in buttons_of(r)),
    ],
    "Origin country/region reprompts also offer 'Use my location' (India, Kazakhstan as origin)": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("India", "India's own cities, plus the locate button", lambda r: "Mumbai" in buttons_of(r) and "📍 Use my location" in buttons_of(r)),
        ("Kazakhstan", "region explanation, plus the locate button",
         lambda r: "country or region" in text_of(r) and "📍 Use my location" in buttons_of(r)),
    ],
    "Heavy typos in one message": [
        ("I wnat to go frmo Londn to Amsterdm in Octobr with 500 euros", "bot responds sensibly (route card or a re-ask)",
         lambda r: bool(r) and ("route_options" in cards_of(r) or "?" in text_of(r))),
    ],
    "Mind change mid-form": [
        ("/plan_trip", "asks origin", lambda r: "travelling from" in text_of(r)),
        ("Berlin", "asks destination", lambda r: "travel?" in text_of(r)),
        ("actually I'm leaving from London, not Berlin", "keeps flow, origin corrected",
         lambda r: "london" in text_of(r) or "travel?" in text_of(r)),
    ],
    "Human handover with email validation": [
        ("talk to a human", "asks for email", lambda r: "email" in text_of(r)),
        ("notanemail", "rejects invalid email", lambda r: "email" in text_of(r)),
        ("traveller@example.com", "confirms handover", lambda r: "passed this along" in text_of(r) or "human travel advisor" in text_of(r)),
    ],
    "Two-stage fallback then handover": [
        ("/greet", "session starts", lambda r: bool(r)),
        ("xkqjzwpv blorf", "first miss: gentle re-prompt", lambda r: bool(r)),
        ("qwrtzp mnbvc", "second miss: offers/starts human handover", lambda r: "email" in text_of(r) or "human" in text_of(r)),
    ],
    "Ethics questions (privacy, offsets, methodology)": [
        ("what data do you store", "privacy answer", lambda r: "your data" in text_of(r)),
        ("how can I offset this", "offset explanation", lambda r: "offset" in text_of(r)),
        ("how do you calculate emissions", "methodology answer", lambda r: "estimate" in text_of(r) or "formula" in text_of(r)),
    ],
    "Page refresh mid-form (silent /greet on same session)": [
        ("/plan_trip", "asks origin", lambda r: "travelling from" in text_of(r)),
        ("Rome", "asks destination", lambda r: "travel?" in text_of(r)),
        ("/greet", "clean restart, no 'Did you mean' garbage", lambda r: "did you mean" not in text_of(r) and "Plan a trip" in buttons_of(r)),
    ],
    "'berlin to delhi' as first message": [
        ("berlin to delhi", "Delhi is answered honestly, never 'Berlin -> Berlin'",
         lambda r: "delhi" in text_of(r) and "route_options" not in cards_of(r)),
    ],
    "lone city inside a rambling first message is the destination": [
        ("I was just thinking about how I wanted to see the northern lights but that seems far so Barcelona could work maybe in spring",
         "asks where from (Barcelona kept as destination)", lambda r: "travelling from" in text_of(r)),
    ],
    "'from X to Y' sentence keeps both cities the right way round": [
        ("I want to go from London to Amsterdam in October with 500 euros", "only the last question is left", ASKS_PRIORITY),
        ("skip", "London -> Amsterdam trip planned",
         lambda r: "london to amsterdam" in text_of(r) or "london → amsterdam" in text_of(r)),
    ],
    "A plain 'no' outside any form is acknowledged": [
        ("/greet", "session starts", lambda r: bool(r)),
        ("no thanks", "friendly acknowledgement", lambda r: "no problem" in text_of(r)),
    ],
    "greet mid-form, then 'yes' is not validated as a city": [
        ("/plan_trip", "asks origin", lambda r: "travelling from" in text_of(r)),
        ("/greet", "greeting", lambda r: "Plan a trip" in buttons_of(r)),
        ("yes", "restarts the form cleanly", lambda r: "did you mean" not in text_of(r) and "travelling from" in text_of(r)),
    ],
    "typed 'yes' / 'start fresh' / 'reset' while a question is open": [
        ("/plan_trip", "asks origin", lambda r: "travelling from" in text_of(r)),
        ("yes", "quietly re-asks", lambda r: "did you mean" not in text_of(r) and "travelling from" in text_of(r)),
        ("start fresh", "starts fresh", lambda r: "starting fresh" in text_of(r) and "did you mean" not in text_of(r)),
        ("reset", "starts fresh", lambda r: "starting fresh" in text_of(r)),
    ],
    "'i want to plan' mid-form restarts instead of being a city": [
        ("/plan_trip", "asks origin", lambda r: "travelling from" in text_of(r)),
        ("i want to plan", "no 'Did you mean Plan?'", lambda r: "did you mean" not in text_of(r) and "travelling from" in text_of(r)),
    ],
    "origin and destination cannot be the same city": [
        ("/plan_trip", "asks origin", lambda r: "travelling from" in text_of(r)),
        ("Berlin", "asks destination", lambda r: "travel?" in text_of(r)),
        ("Berlin", "rejected", lambda r: "already starting from berlin" in text_of(r)),
    ],
    "methodology question mid-form does not become the trip dates": [
        ("/plan_trip", "asks origin", lambda r: "travelling from" in text_of(r)),
        ("London", "asks destination", lambda r: "travel?" in text_of(r)),
        ("Rome", "asks to add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "asks dates", lambda r: "planning to travel" in text_of(r)),
        ("how do you calculate this", "answers, then re-asks dates", lambda r: "planning to travel" in text_of(r)),
        ("next month", "asks budget", lambda r: "budget" in text_of(r)),
        ("600", "asks what matters most", ASKS_PRIORITY),
        ("skip", "summary says 'next month', not the question", lambda r: "for next month" in text_of(r)),
    ],
    "'actually I meant Paris to Vienna' updates BOTH cities": [
        ("I have 800 euros, from London to Vienna in October", "only the last question is left", ASKS_PRIORITY),
        ("skip", "trip planned", lambda r: "route_options" in cards_of(r)),
        ("actually I meant Paris to Vienna", "origin becomes Paris", lambda r: "paris → vienna" in text_of(r) or "origin to paris" in text_of(r)),
    ],
    "edit with no trip does not print 'None'": [
        ("/greet", "session starts", lambda r: bool(r)),
        ("change destination to Rome", "asks where from, no 'None'", lambda r: "none" not in text_of(r) and "travelling from" in text_of(r)),
    ],
    "date ranges and wording in the summary": [
        ("Going from paris to vienna 3rd to 5th of november, 600 budget", "only the last question is left", ASKS_PRIORITY),
        ("skip", "range kept whole",
         lambda r: "3rd to 5th of november" in text_of(r) and "for in" not in text_of(r)),
    ],
    "'in October' reads naturally in the summary": [
        ("I have 800 euros, from Berlin to Amsterdam in October", "only the last question is left", ASKS_PRIORITY),
        ("skip", "no 'for in'", lambda r: "for october" in text_of(r)),
    ],
    "invalid date rejected": [
        ("/plan_trip", "asks origin", lambda r: "travelling from" in text_of(r)),
        ("London", "dest", lambda r: "travel?" in text_of(r)),
        ("Rome", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("32 Foo 2099", "rejected", lambda r: "doesn't look like a date" in text_of(r)),
    ],
    "help words and budget formats": [
        ("/plan_trip", "asks origin", lambda r: "travelling from" in text_of(r)),
        ("idk", "helpful hint, no 'Did you mean'", lambda r: "did you mean" not in text_of(r) and "just tap" in text_of(r)),
        ("back", "helpful hint", lambda r: "did you mean" not in text_of(r)),
        ("London", "dest", lambda r: "travel?" in text_of(r)),
        ("Rome", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("next month", "budget", lambda r: "budget" in text_of(r)),
        ("1.5k", "asks what matters most", ASKS_PRIORITY),
        ("skip", "1.5k accepted as 1500", lambda r: "€1500" in text_of(r)),
    ],
    "opener with trip facts misread as another intent still plans the trip": [
        ("Amsterdam to Barcelona, 450 quid... i mean euros, late September", "only the last question is left", ASKS_PRIORITY),
        ("skip", "trip planned", lambda r: "amsterdam to barcelona" in text_of(r) or "route_options" in cards_of(r)),
    ],
    "'Rome to Rome' then a fresh opener leaves no stale destination": [
        ("from Rome to Rome in May, 500 euros", "rejected", lambda r: "isn't a trip" in text_of(r)),
        ("from Paris to Rome in May, 500 euros", "only the last question is left", ASKS_PRIORITY),
        ("skip", "proper Paris -> Rome", lambda r: "paris to rome" in text_of(r) or "route_options" in cards_of(r)),
    ],
    "empty message still gets a reply": [
        ("   ", "some reply", lambda r: bool(r)),
    ],
    "greeting after a finished trip (page refresh) still greets": [
        ("I have 800 euros, from Berlin to Amsterdam in October", "only the last question is left", ASKS_PRIORITY),
        ("skip", "trip planned", lambda r: "route_options" in cards_of(r)),
        ("/greet", "greeting, not 'not sure how to help'", lambda r: "Plan a trip" in buttons_of(r) and "not sure how to help" not in text_of(r)),
        ("hello", "greeting again", lambda r: "not sure how to help" not in text_of(r) and bool(r)),
    ],
    "same city mid-form multi-fact message is rejected": [
        ("/plan_trip", "asks origin", lambda r: "travelling from" in text_of(r)),
        ("from Paris to Paris in May, 500 euros", "rejected", lambda r: "isn't a trip" in text_of(r) and "route_options" not in cards_of(r)),
    ],
    "'Berlin to Berlin' opener leaves nothing half-set": [
        ("Berlin to Berlin", "rejected", lambda r: "isn't a trip" in text_of(r)),
        ("Rome", "Rome is taken as the ORIGIN answer and destination is still asked", lambda r: "travel?" in text_of(r)),
    ],
    "non-budget numbers are not budgets": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("London", "dest", lambda r: "travel?" in text_of(r)),
        ("Rome", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("next month", "budget", lambda r: "budget" in text_of(r)),
        ("07911123456", "phone number rejected", lambda r: "budget" in text_of(r) and "no strict limit" not in text_of(r)),
        ("-50", "negative rejected", lambda r: "budget" in text_of(r) and "€50" not in text_of(r)),
        ("2 thousand", "asks what matters most", ASKS_PRIORITY),
        ("skip", "2000", lambda r: "€2000" in text_of(r)),
    ],
    "'may' as a verb is not a month; 'in 2 weeks' reads naturally": [
        ("I may visit Berlin from London next month, 300 euros", "only the last question is left", ASKS_PRIORITY),
        ("skip", "date is next month", lambda r: "next month" in text_of(r) and "for may" not in text_of(r)),
    ],
    "a question about a city is not a trip request": [
        ("is Berlin green?", "offers to plan, no form", lambda r: "Plan a trip" in buttons_of(r) and "travelling from" not in text_of(r)),
    ],
    "European thousands formats in the budget answer": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("London", "dest", lambda r: "travel?" in text_of(r)),
        ("Rome", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("next month", "budget", lambda r: "budget" in text_of(r)),
        ("1.200", "asks what matters most", ASKS_PRIORITY),
        ("skip", "€1200 not €1", lambda r: "€1200" in text_of(r)),
    ],
    "'Paris to Paris' opener rejected, nothing half-set": [
        ("Paris to Paris", "rejected", lambda r: "isn't a trip" in text_of(r) and "updated" not in text_of(r)),
    ],
    "a city question gets exactly one reply": [
        ("is Berlin green?", "single offer, no fallback", lambda r: len([x for x in r if x.get("text")]) == 1 and "not sure how to help" not in text_of(r)),
    ],
    "'in 2 weeks' keeps its 'in'": [
        ("I have 500 euros, from London to Rome in 2 weeks", "summary reads 'in 2 weeks'", lambda r: "for in" not in text_of(r) and "for 2 weeks" not in text_of(r)),
    ],
    "'in about 3 weeks' is a start date, not a trip length": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("London", "dest", lambda r: "travel?" in text_of(r)),
        ("Rome", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("in about 3 weeks", "budget", lambda r: "budget" in text_of(r)),
        ("500", "asks what matters most", ASKS_PRIORITY),
        ("skip", "summary keeps 'in about 3 weeks'", lambda r: "in about 3 weeks" in text_of(r) and "for 3 weeks" not in text_of(r)),
    ],
    "hotels asked for a named city, without a trip": [
        ("what hotels do you recommend in Lisbon", "shows Lisbon hotels", lambda r: "hotel_cards" in cards_of(r)),
    ],
    "hotels for a named city while a trip is active": [
        ("I have 800 euros, from London to Rome in October", "only the last question is left", ASKS_PRIORITY),
        ("skip", "trip planned", lambda r: "route_options" in cards_of(r)),
        ("what hotels do you recommend in Lisbon", "Lisbon hotels, one reply", lambda r: "eco-friendly stays in lisbon" in text_of(r) and "not sure how to help" not in text_of(r)),
        ("do you have hotels in Vienna", "Vienna hotels", lambda r: "eco-friendly stays in vienna" in text_of(r) and "not sure how to help" not in text_of(r)),
        ("eco hotels in Berlin", "Berlin hotels, trip NOT changed", lambda r: "eco-friendly stays in berlin" in text_of(r) and "updated" not in text_of(r)),
    ],
    "implausible dotted budgets are re-asked": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("London", "dest", lambda r: "travel?" in text_of(r)),
        ("Rome", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("next month", "budget", lambda r: "budget" in text_of(r)),
        ("1.5", "re-ask, not EUR1.5", lambda r: "€1.5" not in text_of(r) and "budget" in text_of(r)),
        ("100.000.000", "re-ask", lambda r: "budget" in text_of(r) and "€100 " not in text_of(r)),
    ],
    "same-city answer mid-form (origin question and destination question)": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("Paris to Paris", "isn't a trip", lambda r: "isn't a trip" in text_of(r) and "did you mean" not in text_of(r)),
        ("London", "dest", lambda r: "travel?" in text_of(r)),
        ("Rome to Rome", "isn't a trip", lambda r: "isn't a trip" in text_of(r)),
    ],
    "'Paris to Paris' as first message still asks a question": [
        ("Paris to Paris", "rejected and asks again", lambda r: "isn't a trip" in text_of(r) and "?" in text_of(r)),
    ],
    "edit wording for relative dates": [
        ("I have 500 euros, from London to Rome in October", "only the last question is left", ASKS_PRIORITY),
        ("skip", "trip", lambda r: "route_options" in cards_of(r)),
        ("actually make it in 2 weeks", "wording", lambda r: "to in 2 weeks" not in text_of(r)),
    ],
    "'What matters most?' buttons change how stays are ranked": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("Paris", "dest", lambda r: "travel?" in text_of(r)),
        ("Amsterdam", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("October", "budget", lambda r: "budget" in text_of(r)),
        ("100", "offers three priorities", lambda r: {"Lowest carbon", "Balance carbon and price", "Best price"} <= set(buttons_of(r))),
        ('/provide_sustainability_preference{"sustainability_level": "low"}', "Best price puts the cheaper stay first",
         lambda r: hotels_of(r)[:1] == ["Solar Stay Hostel"]),
    ],
    "'Lowest carbon' typed answer ranks the greener stay first": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("Paris", "dest", lambda r: "travel?" in text_of(r)),
        ("Amsterdam", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("October", "budget", lambda r: "budget" in text_of(r)),
        ("100", "priority asked", ASKS_PRIORITY),
        ("zzzqq", "unclear answer is re-asked, not accepted", lambda r: "didn't catch that" in text_of(r) and ASKS_PRIORITY(r)),
        ("lowest carbon please", "greener stay first", lambda r: hotels_of(r)[:1] == ["Green Leaf Boutique Hotel"]),
    ],
    "A complex trip (wheelchair) is offered a human advisor": [
        ("I use a wheelchair, planning London to Paris in October with 800 euros", "priority asked", ASKS_PRIORITY),
        ("skip", "results and an offer to talk to a person",
         lambda r: "route_options" in cards_of(r) and "complex trip" in text_of(r) and "Talk to a human advisor" in buttons_of(r)),
    ],
    "A family trip is offered a human advisor": [
        ("Family of 5 going from London to Paris in October with 900 euros", "priority asked", ASKS_PRIORITY),
        ("skip", "offer mentions the family", lambda r: "a group or family" in text_of(r)),
    ],
    "A trip with 3 destinations is offered a human advisor": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("London", "dest", lambda r: "travel?" in text_of(r)),
        ("Paris", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("yes", "next stop", lambda r: "next stop" in text_of(r)),
        ("Rome", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("yes", "next stop", lambda r: "next stop" in text_of(r)),
        ("Berlin", "3 destinations is the maximum: no more stops offered, dates asked",
         lambda r: "maximum of 3 destinations" in text_of(r) and "planning to travel" in text_of(r) and "add another stop" not in text_of(r)),
        ("October", "budget", lambda r: "budget" in text_of(r)),
        ("2000", "priority asked", ASKS_PRIORITY),
        ("skip", "offer mentions 3 or more destinations", lambda r: "3 or more destinations" in text_of(r)),
    ],
    "An ordinary trip gets no advisor offer": [
        ("I have 800 euros, from London to Paris in October", "priority asked", ASKS_PRIORITY),
        ("skip", "normal next-step prompt", lambda r: "complex trip" not in text_of(r) and "Plan another trip" in buttons_of(r)),
    ],
    "'Delete my data' erases the chat and confirms": [
        ("I have 800 euros, from London to Paris in October", "some conversation", lambda r: bool(r)),
        ("delete my data", "confirms the erasure", lambda r: "deleting this conversation" in text_of(r)),
    ],
    "'Delete my data' works in the middle of the trip form": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("London", "dest", lambda r: "travel?" in text_of(r)),
        ("/delete_my_data", "confirms, form does not treat it as a city", lambda r: "deleting this conversation" in text_of(r) and "did you mean" not in text_of(r)),
    ],
    "An email that contains 'erase' is still an email": [
        ("talk to a human", "asks for email", lambda r: "email" in text_of(r)),
        ("erase.me@example.com", "handover completes, chat is not erased",
         lambda r: "passed this along" in text_of(r) or "human travel advisor" in text_of(r)),
    ],
    "Public transport question for a curated city": [
        ("how is public transport in Paris", "Getting around card for Paris",
         lambda r: "transit_card" in cards_of(r) and "getting around in paris" in text_of(r)),
    ],
    "Public transport question for a city outside our data (Munich)": [
        ("what is the metro like in Munich", "card for Munich, live counts or an honest note",
         lambda r: "transit_card" in cards_of(r) and "getting around in munich" in text_of(r)),
    ],
    "Public transport question without a city asks which one": [
        ("how do I get around the city", "asks which city, with buttons", lambda r: "which city" in text_of(r) and "Rome" in buttons_of(r)),
    ],
    "Public transport question about a country asks for a city": [
        ("public transport in France", "explains it needs a city", lambda r: "country or region" in text_of(r) and "transit_card" not in cards_of(r)),
    ],
    "'Getting around' button after the trip results": [
        ("I have 800 euros, from London to Amsterdam in October", "priority asked", ASKS_PRIORITY),
        ("skip", "results offer a Getting around button", lambda r: "Getting around in Amsterdam" in buttons_of(r)),
        ('/ask_public_transport{"destination": "Amsterdam"}', "Amsterdam card", lambda r: "transit_card" in cards_of(r) and "amsterdam" in text_of(r)),
    ],
    "Public transport question in the middle of the trip form": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("London", "dest", lambda r: "travel?" in text_of(r)),
        ("how good is the metro in Paris", "answers, then re-asks the destination",
         lambda r: "transit_card" in cards_of(r) and "travel?" in text_of(r) and "did you mean" not in text_of(r)),
    ],
    "A departure city outside our data (GPS in Munich) is accepted": [
        ('/modify_trip_slot{"origin": "Munich"}', "accepted as the start, asks where to", lambda r: "travel?" in text_of(r) and "isn't a supported" not in text_of(r)),
    ],
    "A first message with 4 cities keeps only 3 destinations": [
        ("Paris, then Rome, then Berlin, then Vienna", "says the maximum is 3",
         lambda r: "at most 3 destinations" in text_of(r) and "already your destination" not in text_of(r) and "vienna" not in text_of(r).split("kept the first 3")[-1]),
    ],
    "Delhi to Berlin offers only a flight": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("Delhi", "dest", lambda r: "travel?" in text_of(r)),
        ("Berlin", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("October", "budget", lambda r: "budget" in text_of(r)),
        ("1500", "priority asked", ASKS_PRIORITY),
        ("skip", "flight is the only row, with the reason",
         lambda r: route_modes_of(r) == ["flight"] and "different continents" in note_of(r)),
    ],
    "Berlin to Paris offers train, car and flight": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("Berlin", "dest", lambda r: "travel?" in text_of(r)),
        ("Paris", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("October", "budget", lambda r: "budget" in text_of(r)),
        ("1500", "priority asked", ASKS_PRIORITY),
        ("skip", "three rows, no note", lambda r: route_modes_of(r) == ["train", "car", "flight"] and "isn't shown" not in note_of(r)),
    ],
    "Reykjavik to Paris (island) offers only a flight": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("Reykjavik", "dest", lambda r: "travel?" in text_of(r)),
        ("Paris", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("October", "budget", lambda r: "budget" in text_of(r)),
        ("1500", "priority asked", ASKS_PRIORITY),
        ("skip", "flight only, no train or road link", lambda r: route_modes_of(r) == ["flight"] and "no train or road link" in note_of(r)),
    ],
    "Berlin to Lisbon drops the car (too far) but keeps the train": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("Berlin", "dest", lambda r: "travel?" in text_of(r)),
        ("Lisbon", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("October", "budget", lambda r: "budget" in text_of(r)),
        ("1500", "priority asked", ASKS_PRIORITY),
        ("skip", "train and flight, car explained", lambda r: route_modes_of(r) == ["train", "flight"] and "car isn't shown" in note_of(r)),
    ],
    "First message 'from Berlin to Paris' keeps Berlin as the origin": [
        ("I have 1500 euros, from Berlin to Paris in October", "priority asked, not 'Paris to Paris'", lambda r: ASKS_PRIORITY(r) and "isn't a trip" not in text_of(r)),
        ("skip", "route is Berlin -> Paris", lambda r: any(isinstance(x.get("custom"), dict) and (x["custom"].get("origin"), x["custom"].get("destination")) == ("Berlin", "Paris") for x in r)),
    ],
    "Berlin to Rome, 'lowest carbon': train recommended (unweighted)": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("Berlin", "dest", lambda r: "travel?" in text_of(r)),
        ("Rome", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("October", "budget", lambda r: "budget" in text_of(r)),
        ("1500", "priority asked", ASKS_PRIORITY),
        ('/provide_sustainability_preference{"sustainability_level": "high"}', "train recommended, plain wording",
         lambda r: recommended_mode_of(r) == "train" and "lowest-carbon" in why_of(r)),
    ],
    "Berlin to Rome, 'balance carbon and price': train still wins (its carbon lead is bigger)": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("Berlin", "dest", lambda r: "travel?" in text_of(r)),
        ("Rome", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("October", "budget", lambda r: "budget" in text_of(r)),
        ("1500", "priority asked", ASKS_PRIORITY),
        ('/provide_sustainability_preference{"sustainability_level": "medium"}', "train recommended, blended wording",
         lambda r: recommended_mode_of(r) == "train" and "balances carbon and price" in why_of(r)),
    ],
    "Berlin to Rome, 'best price': the cheap live-priced flight outweighs the lower-carbon train": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("Berlin", "dest", lambda r: "travel?" in text_of(r)),
        ("Rome", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("October", "budget", lambda r: "budget" in text_of(r)),
        ("1500", "priority asked", ASKS_PRIORITY),
        ('/provide_sustainability_preference{"sustainability_level": "low"}', "flight recommended, price wording",
         lambda r: recommended_mode_of(r) == "flight" and "weighted toward the lower price" in why_of(r)),
    ],
    "Route card shows the saving, and the impact question is asked once": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("Berlin", "dest", lambda r: "travel?" in text_of(r)),
        ("Paris", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("October", "budget", lambda r: "budget" in text_of(r)),
        ("1500", "priority asked", ASKS_PRIORITY),
        ("skip", "saving line on the route card, then the impact question with 3 answers",
         lambda r: "less than" in savings_of(r) and "did this comparison change your plan" in text_of(r) and {"Yes", "A bit", "No"} <= set(buttons_of(r))),
        ("/impact_somewhat", "thanks, and the next-step buttons are unaffected", lambda r: "thanks" in text_of(r)),
        ("/plan_trip", "a new trip starts", lambda r: "travelling from" in text_of(r)),
    ],
    "Picking flight suggests the train; switching is confirmed": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("Berlin", "dest", lambda r: "travel?" in text_of(r)),
        ("Paris", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("October", "budget", lambda r: "budget" in text_of(r)),
        ("1500", "priority asked", ASKS_PRIORITY),
        ("skip", "route shown", lambda r: "route_options" in cards_of(r)),
        ("I'd rather take the flight", "suggests the train once, with two buttons",
         lambda r: "switch?" in text_of(r) and {"Switch to train", "Keep flight"} <= set(buttons_of(r))),
        ('/confirm_transport_choice{"transport_mode": "train"}', "confirms the switch with the saving", lambda r: "good call" in text_of(r) and "less than" in text_of(r)),
        ("I'd rather take the flight", "not suggested a second time", lambda r: "switch?" not in text_of(r)),
    ],
    "Keeping the higher-carbon mode is respected": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("Berlin", "dest", lambda r: "travel?" in text_of(r)),
        ("Paris", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("October", "budget", lambda r: "budget" in text_of(r)),
        ("1500", "priority asked", ASKS_PRIORITY),
        ("skip", "route shown", lambda r: "route_options" in cards_of(r)),
        ("switch to flight", "suggestion", lambda r: "switch?" in text_of(r)),
        ('/confirm_transport_choice{"transport_mode": "flight"}', "no pressure", lambda r: "no problem" in text_of(r) and "flying it is" in text_of(r)),
    ],
    "Picking the lower-carbon mode straight away is praised, not questioned": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("Berlin", "dest", lambda r: "travel?" in text_of(r)),
        ("Paris", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("October", "budget", lambda r: "budget" in text_of(r)),
        ("1500", "priority asked", ASKS_PRIORITY),
        ("skip", "route shown", lambda r: "route_options" in cards_of(r)),
        ("I'd rather take the train", "good pick, no suggestion", lambda r: "good pick" in text_of(r) and "switch?" not in text_of(r)),
    ],
    "A flight-only route is never questioned": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("Delhi", "dest", lambda r: "travel?" in text_of(r)),
        ("Berlin", "add another stop", lambda r: "add another stop" in text_of(r)),
        ("no", "dates", lambda r: "planning to travel" in text_of(r)),
        ("October", "budget", lambda r: "budget" in text_of(r)),
        ("1500", "priority asked", ASKS_PRIORITY),
        ("skip", "flight only, no saving line", lambda r: route_modes_of(r) == ["flight"] and not savings_of(r)),
        ("I'd rather take the flight", "no suggestion", lambda r: "switch?" not in text_of(r)),
    ],
    "Typed 'clear' after a finished trip resets, it is not a 'no'": [
        ("I have 800 euros, from London to Paris in October", "priority asked", ASKS_PRIORITY),
        ("skip", "trip finished", lambda r: "route_options" in cards_of(r)),
        ("clear", "starts fresh and asks the page to clear", lambda r: "starting fresh" in text_of(r) and was_reset(r) and "no problem" not in text_of(r)),
        ("/plan_trip", "a new trip starts normally", lambda r: "travelling from" in text_of(r)),
    ],
    "Typed 'restart' and 'reset' after a finished trip reset": [
        ("I have 800 euros, from London to Paris in October", "priority asked", ASKS_PRIORITY),
        ("skip", "trip finished", lambda r: "route_options" in cards_of(r)),
        ("restart", "not an edit request", lambda r: was_reset(r) and "couldn't tell what" not in text_of(r)),
        ("reset", "not the fallback", lambda r: was_reset(r) and "not completely sure" not in text_of(r)),
    ],
    "Typed 'start new' and 'exit' in the middle of the form reset": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("start new", "reset, not 'country or region'", lambda r: was_reset(r) and "country or region" not in text_of(r)),
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("exit", "reset, not taken as a city", lambda r: was_reset(r) and "country or region" not in text_of(r) and "did you mean" not in text_of(r)),
    ],
    "A sentence that only contains a reset word is not a reset": [
        ("I want to plan a trip with clear skies in Rome", "no reset", lambda r: not was_reset(r)),
    ],
    # --- version 2 ---
    "A direct carbon question with two cities gets a comparison, not a trip form": [
        ("what are the emissions between London and Rome", "route card for London to Rome",
         lambda r: route_modes_of(r) == ["train", "car", "flight"] and "london → rome" in text_of(r) and "add another stop" not in text_of(r)),
    ],
    "A carbon question with one city asks only for the other one": [
        ("how much does flying to Lisbon pollute", "asks where from", lambda r: "leave from" in text_of(r) and "lisbon" in text_of(r)),
        ("Berlin", "Berlin to Lisbon", lambda r: "berlin → lisbon" in text_of(r) and "route_options" in cards_of(r)),
    ],
    "A carbon question without cities asks for two": [
        ("what is my carbon footprint", "asks for two cities", lambda r: "which two cities" in text_of(r)),
        ("from Paris to Vienna", "compares them", lambda r: "paris → vienna" in text_of(r) and "route_options" in cards_of(r)),
        ("/plan_trip", "planning still works", lambda r: "travelling from" in text_of(r)),
    ],
    "An open carbon question does not trap the user": [
        ("what is my carbon footprint", "asks for two cities", lambda r: "which two cities" in text_of(r)),
        ("can I talk to a human", "goes to a person", lambda r: "email" in text_of(r)),
    ],
    "A carbon question in the middle of a trip keeps the trip": [
        ("/plan_trip", "origin", lambda r: "travelling from" in text_of(r)),
        ("Berlin", "destination", lambda r: "like to travel" in text_of(r)),
        ("what are the emissions between London and Rome", "compares it, then asks the open question again",
         lambda r: "london → rome" in text_of(r) and "like to travel" in text_of(r)),
        ("Vienna", "the trip still starts in Berlin", lambda r: "berlin → vienna" in text_of(r)),
    ],
    "The start city is never invented": [
        ('/modify_trip_slot{"destination": "Berlin"}', "asks for the rest", lambda r: "none" not in text_of(r)),
        ("how are the emissions calculated", "general explanation, no made-up route",
         lambda r: "formula" in text_of(r) and "none →" not in text_of(r) and "for london" not in text_of(r)),
    ],
    "Carbon for two cities outside our data": [
        ("what are the emissions between Munich and Oslo", "real distance, no hotels needed", lambda r: "munich → oslo" in text_of(r) and "route_options" in cards_of(r)),
    ],
    "A real complaint gets an apology and a way out": [
        ("this bot is useless", "apology with a person", lambda r: "sorry" in text_of(r) and "Talk to a human advisor" in buttons_of(r)),
    ],
    "Out-of-scope request declined politely": [
        ("tell me a joke", "declines / redirects", lambda r: bool(r) and "route_options" not in cards_of(r)),
    ],
}

# This one checks a live flight price, so it only makes sense when the action server has a Travelpayouts key.
NEEDS_LIVE_PRICES = "Berlin to Rome, 'best price': the cheap live-priced flight outweighs the lower-carbon train"
if "--no-keys" in sys.argv:
    SCENARIOS.pop(NEEDS_LIVE_PRICES)

FULL_TRIP = ["/plan_trip", "London", "Amsterdam", "no", "10 to 14 October", "600", "skip"]


def run_scenarios():
    results, latencies = [], []
    for name, steps in SCENARIOS.items():
        sender = "e2e-" + uuid.uuid4().hex[:8]
        step_results = []
        for message, expectation, check in steps:
            try:
                replies, secs = say(sender, message)
                ok = bool(check(replies))
            except Exception as exc:  # network/JSON failure counts as a failed step
                replies, secs, ok = [], 0.0, False
                expectation += f" (error: {exc})"
            latencies.append({"scenario": name, "message": message, "seconds": round(secs, 3)})
            step_results.append({"message": message, "expect": expectation, "passed": ok, "seconds": round(secs, 3)})
        results.append({"scenario": name, "passed": all(s["passed"] for s in step_results), "steps": step_results})
    return results, latencies


ORIGINS = ["London", "Paris", "Berlin", "Amsterdam", "Rome", "Barcelona"]
DESTINATIONS = ["Amsterdam", "Lisbon", "Vienna", "Copenhagen", "Rome", "Berlin", "Paris", "Barcelona"]


def one_full_trip(index):
    """A full trip for a simulated user; cities vary per user so the
    action server's API cache can't make the load test look easier."""
    sender = "load-" + uuid.uuid4().hex[:8]
    origin = ORIGINS[index % len(ORIGINS)]
    destination = next(d for d in DESTINATIONS[index % len(DESTINATIONS):] + DESTINATIONS if d != origin)
    times, ok = [], True
    for message in ["/plan_trip", origin, destination, "no", "10 to 14 October", str(400 + 50 * (index % 10)), "skip"]:
        try:
            replies, secs = say(sender, message)
        except Exception:
            return times, False
        times.append(secs)
        ok = ok and bool(replies)
    return times, ok


def run_load(users):
    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=users) as pool:
        runs = list(pool.map(one_full_trip, range(users)))
    wall = time.perf_counter() - start
    all_times = [t for times, _ in runs for t in times]
    return {"concurrent_users": users, "trips_completed": sum(ok for _, ok in runs), "wall_seconds": round(wall, 2),
            "turn_p50": round(statistics.median(all_times), 3), "turn_p95": round(percentile(all_times, 95), 3),
            "turn_max": round(max(all_times), 3)}


def percentile(values, pct):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(pct / 100 * (len(ordered) - 1))))]


def summarise(latencies):
    secs = [l["seconds"] for l in latencies]
    light = [l["seconds"] for l in latencies if l["message"] != FULL_TRIP[-1] and "budget" not in l["message"]]
    return {
        "turns": len(secs), "p50": round(statistics.median(secs), 3), "p95": round(percentile(secs, 95), 3),
        "max": round(max(secs), 3), "under_3s": sum(s < 3 for s in secs), "over_3s": [l for l in latencies if l["seconds"] >= 3],
    }


def main():
    OUT.mkdir(exist_ok=True)
    results, latencies = run_scenarios()
    lat = summarise(latencies)
    loads = [run_load(n) for n in (5, 20)]
    report = {"scenarios": results, "latency": lat, "load": loads}
    (OUT / "scenario_report.json").write_text(json.dumps(report, indent=2))

    lines = ["# End-to-end scenario and latency report", "", "## Scenarios", "", "| Scenario | Result | Steps passed |", "|---|---|---|"]
    for r in results:
        lines.append(f"| {r['scenario']} | {'PASS' if r['passed'] else 'FAIL'} | {sum(s['passed'] for s in r['steps'])}/{len(r['steps'])} |")
    failed = [(r["scenario"], s) for r in results for s in r["steps"] if not s["passed"]]
    if failed:
        lines += ["", "### Failed steps", ""] + [f"- {n}: `{s['message']}` expected: {s['expect']}" for n, s in failed]
    lines += ["", "## Latency (single user, per turn)", "",
              f"- Turns measured: {lat['turns']}; median {lat['p50']} s; 95th percentile {lat['p95']} s; max {lat['max']} s",
              f"- Turns under the 3-second target: {lat['under_3s']}/{lat['turns']}"]
    if lat["over_3s"]:
        lines += ["- Turns at or over 3 s:"] + [f"  - {l['scenario']}: `{l['message']}` took {l['seconds']} s" for l in lat["over_3s"]]
    lines += ["", "## Concurrency", "", "| Simulated users | Trips completed | Wall time (s) | Turn p50 (s) | Turn p95 (s) | Turn max (s) |", "|---|---|---|---|---|---|"]
    for l in loads:
        lines.append(f"| {l['concurrent_users']} | {l['trips_completed']}/{l['concurrent_users']} | {l['wall_seconds']} | {l['turn_p50']} | {l['turn_p95']} | {l['turn_max']} |")
    (OUT / "scenario_report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    sys.exit(0 if all(r["passed"] for r in results) else 1)


if __name__ == "__main__":
    main()
