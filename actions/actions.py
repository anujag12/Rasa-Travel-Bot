"""Custom actions for the Go-Eco Travel Advisor.

Rasa loads every module in this folder. Where things live:
  config.py        settings, city lists, small shared helpers
  dates.py         reading dates, rejecting past or reversed ones
  places.py        cities, countries, budgets and other trip facts from free text
  city_facts.py    offline coordinates and countries for 157 known cities
  carbon_question.py  "how much CO2 is Berlin to Paris?" without planning a trip
  services.py      Climatiq, OpenCage, Travelpayouts, OpenTripMap, distance maths
  route_modes.py   which of train, car and flight are realistic for a route
  results.py       route, offset, hotel and activity actions
  local_transport.py public transport availability ("Getting around" card)
  trip_flow.py     asking questions, starting from free text, editing and reopening a trip
  forms.py         validation for the trip form and the handover form
  interruptions.py side questions, fallback, human handover, and form guards
  privacy.py       erasing chats on request and the automatic retention purge

External calls never crash the bot: on an error or a missing key they return None
and the caller falls back to a documented estimate.
"""

from . import carbon_question, city_facts, config, dates, forms, interruptions, local_transport, places, privacy, results, route_modes, services, trip_flow  # noqa: F401
