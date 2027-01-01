"""Actions for things that interrupt the flow: side questions, fallback, human handover, and
guards that stop misclassified text from hijacking an open form."""

import re
from typing import Any, Dict, List, Text

from rasa_sdk import Action, Tracker
from rasa_sdk.events import ActiveLoop, FollowupAction, SlotSet
from rasa_sdk.executor import CollectingDispatcher

import handover_store

from .carbon_question import finish_carbon_question
from .city_facts import cities_in_text
from .config import format_budget
from .privacy import erase_conversation_later
from .forms import ValidateHandoverForm, ValidateTripForm
from .local_transport import TRANSPORT_CUES, ActionShowPublicTransport
from .places import extract_extra_trip_facts, find_origin_destination_in_text, looks_like_trip_opener, parse_priority
from .results import METHODOLOGY_CUES, ActionExplainCarbonMethodology, ActionShowCarbonOffsets, complexity_reasons
from .trip_flow import ActionModifyTripSlot, ActionResetTripSlots

OFFSET_CUES = re.compile(r"offset|neutral|compensat|carbon|co2|emission|cancel out", re.IGNORECASE)
PRIVACY_CUES = re.compile(r"data|privacy|gdpr|stor|personal|delet|email|secur|safe|track|information|share|record|access|private", re.IGNORECASE)


def reprocess_as_slot_value(form_validator_cls, tracker: Tracker, dispatcher: CollectingDispatcher, domain: Dict[Text, Any]):
    """Run the real validate_<requested_slot> on the message text.

    The deny/greet guards call this once they decide a message was misclassified.
    "Delhi" is read as `greet`, so without a real validation the user could never
    enter it, typed or tapped, because both send the same text.
    """
    requested_slot = tracker.get_slot("requested_slot")
    text = tracker.latest_message.get("text") or ""
    if not requested_slot:
        return []
    validator = form_validator_cls()
    method = getattr(validator, f"validate_{requested_slot}", None)
    if not method:
        return []
    result = method(text, dispatcher, tracker, domain) or {}
    return [SlotSet(key, value) for key, value in result.items()]


def treat_as_answer(form_validator_cls, form_name, tracker: Tracker, dispatcher: CollectingDispatcher, domain: Dict[Text, Any]):
    """Validate the text as the open slot's answer, then hand control back to the form."""
    return reprocess_as_slot_value(form_validator_cls, tracker, dispatcher, domain) + [FollowupAction(form_name)]


class ActionHandleTripFormInfoQuestion(Action):
    """Answer a methodology, offset or privacy question asked mid-form, then continue the form.

    The classifier gives short junk like "reset" these intents, and they skip form
    validation, so a real answer could be lost. The text must contain a cue word for
    the intent; otherwise it is treated as the answer to the open question.
    """

    def name(self) -> Text:
        return "action_handle_trip_form_info_question"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        intent = tracker.latest_message.get("intent", {}).get("name")
        text = tracker.latest_message.get("text") or ""
        # While "what matters most?" is open, "lowest carbon please" is its answer, not an offset question.
        if tracker.get_slot("requested_slot") == "sustainability_level" and parse_priority(text):
            return treat_as_answer(ValidateTripForm, "trip_form", tracker, dispatcher, domain)
        cues = {
            "ask_carbon_methodology": METHODOLOGY_CUES,
            "ask_carbon_offset": OFFSET_CUES,
            "ask_data_privacy": PRIVACY_CUES,
            "ask_public_transport": TRANSPORT_CUES,
        }.get(intent)
        if cues is None or not cues.search(text):
            return treat_as_answer(ValidateTripForm, "trip_form", tracker, dispatcher, domain)
        if intent == "ask_carbon_methodology":
            ActionExplainCarbonMethodology().run(dispatcher, tracker, domain)
        elif intent == "ask_carbon_offset":
            ActionShowCarbonOffsets().run(dispatcher, tracker, domain)
        elif intent == "ask_public_transport":
            ActionShowPublicTransport().run(dispatcher, tracker, domain)
        else:
            dispatcher.utter_message(response="utter_data_privacy")
        return [FollowupAction("trip_form")]


def ran_already_this_turn(tracker: Tracker, action_name: Text) -> bool:
    """True if `action_name` already fired since the last real user message.

    Low NLU confidence and low Core confidence can both trigger this same action in one
    turn. Without this check that counted one miss as two, and jumped straight to a human.
    """
    for event in reversed(tracker.events):
        if event.get("event") == "user":
            return False
        if event.get("event") == "action" and event.get("name") == action_name:
            return True
    return False


# Below this, a "complaint" is treated like any other unclear message.
MIN_COMPLAINT_CONFIDENCE = 0.6


class ActionDefaultFallback(Action):
    """The dedicated fallback rule: low NLU confidence (nlu_fallback) and low Core confidence
    (Rasa's own reserved trigger for this action name) both land here.

    First miss: a gentle re-prompt with buttons. Second miss in a row: hand over to a human.
    """

    def name(self) -> Text:
        return "action_default_fallback"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        if ran_already_this_turn(tracker, self.name()):
            return [FollowupAction("action_listen")]   # returning nothing let the policy call this again until the bot went silent
        # Low confidence does not mean useless: "I have €800, from Berlin to Amsterdam in October" can sit right at
        # the fallback limit, which moves between trainings. Try our own extraction first, only outside a form.
        if not tracker.active_loop.get("name"):
            carbon = finish_carbon_question(dispatcher, tracker)
            if carbon is not None:
                return carbon + [FollowupAction("action_listen")]
            extra = extract_extra_trip_facts(tracker.latest_message.get("text") or "", exclude_slot="")
            if extra:
                if tracker.get_slot("destination"):
                    # Call the edit action directly and end with a listen (see
                    # ActionHandleProvideIntentOutsideForm).
                    events = ActionModifyTripSlot().run(dispatcher, tracker, domain)
                    return list(events) + [FollowupAction("action_listen")]
                return [FollowupAction("action_start_trip_from_free_text")]

        fallback_count = (tracker.get_slot("fallback_count") or 0) + 1

        if fallback_count >= 2:
            dispatcher.utter_message(response="utter_default_fallback_stage_2")
            return [SlotSet("fallback_count", 0), FollowupAction("handover_form")]

        dispatcher.utter_message(response="utter_default_fallback_stage_1")
        return [SlotSet("fallback_count", fallback_count)]


class ActionHandleFrustration(Action):
    """Apologise for a real complaint. The topic is easy to misread, so check the text and the confidence first."""

    def name(self) -> Text:
        return "action_handle_frustration"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        latest = tracker.latest_message
        text = latest.get("text") or ""
        if len(cities_in_text(text)) >= 2 or looks_like_trip_opener(text):
            return [FollowupAction("action_start_trip_from_free_text")]   # "Paris, then Rome, then Berlin" is a trip
        if not text.startswith("/") and ((latest.get("intent") or {}).get("confidence") or 0) < MIN_COMPLAINT_CONFIDENCE:
            return [FollowupAction("action_default_fallback")]
        dispatcher.utter_message(response="utter_frustration")
        return []


def mask_email(email):
    """Hide most of an email for logs: 'j***e@example.com'."""
    if not email or "@" not in email:
        return email
    local, domain = email.split("@", 1)
    masked_local = local[0] + "*" if len(local) <= 2 else local[0] + "*" * (len(local) - 2) + local[-1]
    return f"{masked_local}@{domain}"


def build_handover_transcript(tracker: Tracker, max_entries: int = 40) -> List[Dict[str, str]]:
    """Recent user and bot messages, so the advisor sees what was said."""
    entries = []
    for event in tracker.events:
        kind = event.get("event")
        text = (event.get("text") or "").strip()
        if kind == "user" and text:
            if text.startswith("/"):
                intent = (event.get("parse_data", {}).get("intent", {}) or {}).get("name") or text.lstrip("/")
                text = f"[tapped a button: {intent}]"
            entries.append({"role": "user", "text": text})
        elif kind == "bot" and text:
            entries.append({"role": "bot", "text": text})
    return entries[-max_entries:]


ERASE_WORDS = re.compile(r"delet|erase|erasure|remove|forget|forgotten|wipe|clear|gdpr", re.IGNORECASE)


def looks_like_real_erase_request(tracker: Tracker) -> bool:
    """The button payload, or text with an erase word that is not an email address.

    Erasing cannot be undone, so the label alone is not enough: "erase.me@example.com" was
    classified as delete_my_data because of its first word.
    """
    text = tracker.latest_message.get("text") or ""
    return text.startswith("/delete_my_data") or (bool(ERASE_WORDS.search(text)) and "@" not in text)


class ActionDeleteMyData(Action):
    """Delete this conversation and any advisor request from the server (the user's erase request)."""

    def name(self) -> Text:
        return "action_delete_my_data"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        if not looks_like_real_erase_request(tracker):
            form = tracker.active_loop.get("name")
            if form == "trip_form":
                return treat_as_answer(ValidateTripForm, "trip_form", tracker, dispatcher, domain)
            if form == "handover_form":
                return treat_as_answer(ValidateHandoverForm, "handover_form", tracker, dispatcher, domain)
            if looks_like_real_human_request(tracker):
                return [FollowupAction("handover_form")]
            return [FollowupAction("action_default_fallback")]
        handover_store.delete_by_session(tracker.sender_id)
        erase_conversation_later(tracker.sender_id)
        dispatcher.utter_message(
            text=(
                "Done. I'm deleting this conversation and any advisor request from your session; it takes "
                "a few seconds. Trips saved in your browser stay until you press Clear. If you write again, "
                "it starts a new chat."
            ),
            json_message={"type": "chat_erased"},
        )
        return [ActiveLoop(None), FollowupAction("action_listen")]


class ActionHumanHandover(Action):
    """Save the trip context for a human advisor and confirm to the user."""

    def name(self) -> Text:
        return "action_human_handover"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        context = {
            "origin": tracker.get_slot("origin"),
            "destination": tracker.get_slot("destination"),
            "travel_dates": tracker.get_slot("travel_dates"),
            "budget": tracker.get_slot("budget"),
            "sustainability_level": tracker.get_slot("sustainability_level"),
            "transport_mode": tracker.get_slot("transport_mode"),
            "user_email": tracker.get_slot("user_email"),
            "last_user_message": tracker.latest_message.get("text"),
        }

        # The log line proves the handover fired. The email is masked so it is not in plain text in the logs.
        log_context = {**context, "user_email": mask_email(context["user_email"])}
        print(f"[HUMAN HANDOVER] Escalating conversation with context: {log_context}")

        # Save for the admin portal. A storage error must not break the user's confirmation.
        try:
            record_id = handover_store.add_handover({
                **context,
                "session_id": tracker.sender_id,
                "extra_stops": tracker.get_slot("extra_destinations") or [],
                "flags": complexity_reasons(tracker),
                "transcript": build_handover_transcript(tracker),
            })
            print(f"[HUMAN HANDOVER] Saved as request #{record_id} for the admin portal")
        except Exception as exc:
            print(f"[HUMAN HANDOVER] WARNING: could not save request for the admin portal: {exc}")

        # Built from the slots we really have: someone who asks for a human before any trip
        # question has no details to pass on, and saying otherwise would be misleading.
        fields = []
        if context["origin"]:
            fields.append(f"From: {context['origin']}")
        if context["destination"]:
            fields.append(f"To: {context['destination']}")
        if context["travel_dates"]:
            fields.append(f"Dates: {context['travel_dates']}")
        if context["budget"]:
            fields.append(f"Budget: {format_budget(context['budget'])}")

        email = context["user_email"]
        if fields:
            summary = " · ".join(fields)
            dispatcher.utter_message(
                text=(
                    f"Thanks — I've passed this along to a human travel advisor:\n{summary}\n"
                    f"They'll be in touch at {email} soon."
                )
            )
        else:
            dispatcher.utter_message(
                text=(
                    "Thanks — I've let a human travel advisor know you'd like to chat. "
                    f"You haven't given me any trip details yet, so they'll start from scratch with you at "
                    f"{email} soon."
                )
            )

        return []


# The classifier can label ordinary text as `deny`, `greet`, `plan_trip`, `modify_trip_slot` or
# `request_human_advisor` mid-form, and the rules trust the label alone. Each guard below checks the text too.

# A short ambiguous word ("no", "stop", "cancel") is a refusal only as the whole message: "no rush" or
# "make a stop in Vienna" must not cancel the trip. Multi-word phrases are safe to match anywhere.
DENY_EXACT_MESSAGES = {"no", "nope", "nah", "no thanks", "no thank you", "cancel", "stop"}
# No apostrophes ("dont"): they are stripped from the text before matching.
DENY_REFUSAL_PHRASES = [
    "never mind", "forget it", "not really", "not interested",
    "rather not", "dont want", "dont think so", "not now",
]


def looks_like_real_refusal(tracker: Tracker) -> bool:
    text = (tracker.latest_message.get("text") or "").lower().strip().strip(".!?,")
    if text in DENY_EXACT_MESSAGES:
        return True
    text = text.replace("'", "")
    guess = tracker.latest_message.get("intent") or {}
    if guess.get("name") == "deny" and (guess.get("confidence") or 0) >= 0.7 and re.search(r"\b(cancel|stop|forget|bother|not interested)\b", text):
        return True
    return any(p in text for p in DENY_REFUSAL_PHRASES)


class ActionHandleTripFormDeny(Action):
    """Cancel the trip form only if the text is a real refusal; otherwise treat it as an answer."""

    def name(self) -> Text:
        return "action_handle_trip_form_deny"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        # A bare "no" is the correct answer to "add another stop?", not a refusal.
        if tracker.get_slot("requested_slot") != "add_another_stop" and looks_like_real_refusal(tracker):
            dispatcher.utter_message(response="utter_flow_cancelled")
            # Clear the filled slots too, so a cancel really means a clean start.
            reset_events = ActionResetTripSlots().run(dispatcher, tracker, domain)
            # End with a listen. Otherwise the policy could restart trip_form at once.
            return reset_events + [ActiveLoop(None), FollowupAction("action_listen")]
        # Run the form again this turn. Otherwise active_loop stays "rejected" and a later,
        # unrelated message could interrupt the form.
        return treat_as_answer(ValidateTripForm, "trip_form", tracker, dispatcher, domain)


class ActionHandleHandoverDeny(Action):
    """The same deny guard, for the handover form."""

    def name(self) -> Text:
        return "action_handle_handover_deny"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        if looks_like_real_refusal(tracker):
            dispatcher.utter_message(response="utter_flow_cancelled")
            return [ActiveLoop(None), FollowupAction("action_listen")]
        # Run the form again, or a valid email sent next would hit the fallback.
        return treat_as_answer(ValidateHandoverForm, "handover_form", tracker, dispatcher, domain)


# The frontend sends "/greet" on every page load and refresh, which must reset an open form. That payload
# is trusted. Free text needs a real greeting word, because "delhi" can be classified as `greet`.
GREET_KEYWORDS = {"hi", "hello", "hey", "yo", "morning", "afternoon", "evening"}


def looks_like_real_greeting(tracker: Tracker) -> bool:
    text = tracker.latest_message.get("text") or ""
    if text.startswith("/greet"):
        return True
    words = set(re.findall(r"[a-z']+", text.lower()))
    return bool(words & GREET_KEYWORDS)


class ActionHandleTripFormGreet(Action):
    """Reset the trip form only for a real greeting; otherwise treat the text as an answer."""

    def name(self) -> Text:
        return "action_handle_trip_form_greet"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        if looks_like_real_greeting(tracker):
            dispatcher.utter_message(response="utter_greet")
            # Clear the slots too, so the "clean start" is real.
            reset_events = ActionResetTripSlots().run(dispatcher, tracker, domain)
            return reset_events + [ActiveLoop(None), FollowupAction("action_listen")]
        return treat_as_answer(ValidateTripForm, "trip_form", tracker, dispatcher, domain)


class ActionHandleHandoverFormGreet(Action):
    """The same greet guard, for the handover form."""

    def name(self) -> Text:
        return "action_handle_handover_form_greet"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        if looks_like_real_greeting(tracker):
            dispatcher.utter_message(response="utter_greet")
            return [ActiveLoop(None), FollowupAction("action_listen")]
        return treat_as_answer(ValidateHandoverForm, "handover_form", tracker, dispatcher, domain)


# Same guard for three more intents that can hijack a form: plan_trip ("somewhere green and not too pricey"
# could wipe every slot), modify_trip_slot ("Paris, and can we skip ahead, I dont have time for 20 questions"
# could make a €20 budget) and request_human_advisor (vague text escalating to a human nobody asked for).
def is_explicit_payload(tracker: Tracker, prefix: Text) -> bool:
    text = tracker.latest_message.get("text") or ""
    return text.startswith(prefix)


PLAN_TRIP_PHRASES = ["start over", "restart", "new trip", "plan another", "plan a trip", "begin again", "start again"]
MODIFY_SLOT_PHRASES = ["change", "actually", "instead", "update", "modify", "switch to", "correct that"]
HUMAN_ADVISOR_PHRASES = ["human", "person", "advisor", "agent", "representative", "someone else", "real person"]


def looks_like_real_plan_trip(tracker: Tracker) -> bool:
    if is_explicit_payload(tracker, "/plan_trip"):
        return True
    text = (tracker.latest_message.get("text") or "").lower()
    if any(p in text for p in PLAN_TRIP_PHRASES):
        return True
    # "help me plan" is clear enough. Two words needed, so a bare "Plan" (a small town) stays an answer.
    return len(text.split()) >= 2 and bool(re.search(r"\b(plan|planning|organi[sz]e|arrange)\b", text))


def looks_like_real_modify_request(tracker: Tracker) -> bool:
    if is_explicit_payload(tracker, "/modify_trip_slot"):
        return True
    text = (tracker.latest_message.get("text") or "").lower()
    return any(p in text for p in MODIFY_SLOT_PHRASES)


def looks_like_real_human_request(tracker: Tracker) -> bool:
    if is_explicit_payload(tracker, "/request_human_advisor"):
        return True
    text = (tracker.latest_message.get("text") or "").lower()
    guess = tracker.latest_message.get("intent") or {}
    sure = guess.get("name") == "request_human_advisor" and (guess.get("confidence") or 0) >= 0.8
    return any(p in text for p in HUMAN_ADVISOR_PHRASES) or (sure and len(text.split()) >= 3)


class ActionHandleTripFormPlanTrip(Action):
    """Guard for the "plan a new trip interrupts the form" rule."""

    def name(self) -> Text:
        return "action_handle_trip_form_plan_trip"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        if looks_like_real_plan_trip(tracker):
            events = ActionResetTripSlots().run(dispatcher, tracker, domain)
            return events + [FollowupAction("trip_form")]
        return treat_as_answer(ValidateTripForm, "trip_form", tracker, dispatcher, domain)


class ActionHandleTripFormModifySlot(Action):
    """Guard for the "change a trip detail while the form is open" rule."""

    def name(self) -> Text:
        return "action_handle_trip_form_modify_slot"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        if looks_like_real_modify_request(tracker):
            return [FollowupAction("action_modify_trip_slot")]
        return treat_as_answer(ValidateTripForm, "trip_form", tracker, dispatcher, domain)


class ActionSayGoodbye(Action):
    """Say goodbye, unless a long message that names a city was misread as one: then start the trip."""

    def name(self) -> Text:
        return "action_say_goodbye"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        text = tracker.latest_message.get("text") or ""
        if len(text.split()) > 6:
            _, lone_city = find_origin_destination_in_text(text, prefer="destination")
            if looks_like_trip_opener(text) or lone_city:
                return [FollowupAction("action_start_trip_from_free_text")]
        dispatcher.utter_message(response="utter_goodbye")
        return []


class ActionResetChat(Action):
    """Typed "reset" / "clear" / "start new": clear the trip and start over, like the Reset button.

    The chat_reset card tells the frontend to clear the visible conversation as well.
    """

    def name(self) -> Text:
        return "action_reset_chat"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        events = ActionResetTripSlots().run(dispatcher, tracker, domain)
        dispatcher.utter_message(text="Okay, starting fresh.", json_message={"type": "chat_reset"})
        return events + [SlotSet("fallback_count", 0), ActiveLoop(None), FollowupAction("action_listen")]


class ActionHandleHumanRequest(Action):
    """Start the handover form, unless the text is really a whole trip that was misread as a human request."""

    def name(self) -> Text:
        return "action_handle_human_request"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        text = tracker.latest_message.get("text") or ""
        if not looks_like_real_human_request(tracker) and looks_like_trip_opener(text):
            return [FollowupAction("action_start_trip_from_free_text")]
        return [FollowupAction("handover_form")]


class ActionHandleTripFormHumanRequest(Action):
    """Guard for the "ask for a human while the form is open" rule."""

    def name(self) -> Text:
        return "action_handle_trip_form_human_request"

    def run(self, dispatcher: CollectingDispatcher, tracker: Tracker, domain: Dict[Text, Any]):
        if looks_like_real_human_request(tracker):
            return [ActiveLoop(None), FollowupAction("handover_form")]
        return treat_as_answer(ValidateTripForm, "trip_form", tracker, dispatcher, domain)
