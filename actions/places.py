"""Understanding what the user typed: cities, countries, budgets and other trip facts."""

import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Text

from rasa_sdk.executor import CollectingDispatcher
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from .config import LOCATE_BUTTON, OTHER_CITY_BUTTON, SUPPORTED_DESTINATION_CITIES, SUPPORTED_ORIGIN_CITIES, city_buttons
from .dates import _embedded_date_year_span, extract_date_phrase


def load_city_reference() -> List[Text]:
    """Large list of real cities, used only to fix typos (data/city_reference.json)."""
    path = Path(__file__).resolve().parent.parent / "data" / "city_reference.json"
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)["cities"]


def load_country_cities() -> Dict[Text, List[Text]]:
    """Country name (lowercase) -> its best-known cities (data/country_cities.json)."""
    path = Path(__file__).resolve().parent.parent / "data" / "country_cities.json"
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)["countries"]


class TfidfCityMatcher:
    """Typo correction with character n-gram TF-IDF and cosine similarity.

    It only suggests a match and never accepts it silently: a wrong guess is
    worse than asking the user to confirm.
    """

    def __init__(self, vocabulary: List[Text]):
        self.vocabulary = vocabulary
        # ngram (1, 3): single characters still help when a typo scrambles longer pieces.
        self.vectorizer = TfidfVectorizer(analyzer="char_wb", ngram_range=(1, 3))
        self.matrix = self.vectorizer.fit_transform([c.lower() for c in vocabulary])

    def suggest(self, text: Text, threshold: float = 0.5):
        value = (text or "").strip()
        if not value:
            return None
        query_vec = self.vectorizer.transform([value.lower()])
        similarities = cosine_similarity(query_vec, self.matrix)[0]
        best_idx = int(similarities.argmax())
        if similarities[best_idx] >= threshold:
            return self.vocabulary[best_idx]
        return None


# Built once at start. It knows our curated cities and a large list of real ones, so a typo can be fixed towards either.
_CITY_MATCHER = TfidfCityMatcher(
    sorted(set(SUPPORTED_ORIGIN_CITIES) | set(SUPPORTED_DESTINATION_CITIES) | set(load_city_reference()))
)

# Countries get their own matcher, so "Rawanda" becomes Rwanda and not a random city.
COUNTRY_CITIES = load_country_cities()
_COUNTRY_MATCHER = TfidfCityMatcher(list(COUNTRY_CITIES.keys()))
COUNTRY_MATCH_THRESHOLD = 0.5


def suggest_country_cities(text: Text):
    """If the text names a country we know (typos allowed), return (name, [cities]), else None."""
    if not text or len(text.split()) > 4:
        return None
    match = _COUNTRY_MATCHER.suggest(text, threshold=COUNTRY_MATCH_THRESHOLD)
    if not match:
        return None
    cities = COUNTRY_CITIES[match]
    if text.strip().lower() in (c.lower() for c in cities):
        # "Mexico City" also looks like "mexico", but it is already a city.
        return None
    return match.title(), cities


def extract_country_candidate(text: Text):
    """Find a country name at the end of a short opener ("I want to go to Italy").

    Only the tail of the sentence is checked: a long sentence can look like a
    country name by accident. Returns the raw text, or None.
    """
    tail_match = re.search(
        r"\b(?:to|in|visit|see|explore|towards?)\s+([A-Z][A-Za-z'-]+(?:\s+[A-Z][A-Za-z'-]+)?)\s*[.!?]*$",
        text,
    )
    candidates = [tail_match.group(1)] if tail_match else []
    # No trigger word ("how about Portugal"): use the last capitalised word(s).
    words = text.strip().rstrip(".!?").split()
    if words and words[-1][:1].isupper():
        second_last_capitalised = len(words) >= 2 and words[-2][:1].isupper()
        candidates.append(f"{words[-2]} {words[-1]}" if second_last_capitalised else words[-1])
    for candidate in candidates:
        if suggest_country_cities(candidate):
            return candidate
    return None


def offer_country_cities(dispatcher: CollectingDispatcher, country_name: Text, cities: List[Text], is_origin: bool = False) -> None:
    """Offer a country's own cities as buttons (used by the origin and destination checks)."""
    locate = [LOCATE_BUTTON] if is_origin else []
    dispatcher.utter_message(
        text=f"{country_name} has a few great options - which city?",
        buttons=city_buttons(cities) + locate + [OTHER_CITY_BUTTON],
    )


# "to" can also start a verb ("wanted TO see"), which does not name a place.
TO_INFINITIVE_VERBS = {
    "see", "go", "visit", "travel", "fly", "explore", "discover",
    "check", "find", "do", "make", "get", "take", "come", "be",
    "stay", "look", "watch", "learn", "meet", "start", "plan",
    "say", "think", "consider", "try", "ask", "tell", "spend",
}


def earliest_city(cities, window: Text):
    """The city that appears first in the window, so "Berlin to Paris" does not depend on list order."""
    found = [(window.find(c.lower()), -len(c), c) for c in cities if c.lower() in window]
    return min(found)[2] if found else None


def find_origin_destination_in_text(text: Text, prefer: Text = None):
    """Best guess at (origin, destination) in a sentence such as "from Berlin to Amsterdam".

    Looks for "from X" and "to X" first. A plain search cannot tell the two apart
    when both cities are in the text. `prefer` says which slot a lone city belongs
    to; the two slot validators pass it, the multi-slot caller does not.
    """
    lower = text.lower()
    origin, destination = None, None

    from_idx = lower.find("from ")
    if from_idx != -1:
        window = lower[from_idx + 5: from_idx + 35]
        origin = earliest_city(SUPPORTED_ORIGIN_CITIES, window)

    # Look for " to " after "from ", or "want TO travel from Berlin to Amsterdam"
    # would match the wrong one.
    to_search_start = from_idx + 5 if from_idx != -1 else 0
    to_idx = lower.find(" to ", to_search_start)
    if to_idx != -1:
        window = lower[to_idx + 4: to_idx + 34]
        destination = earliest_city(SUPPORTED_DESTINATION_CITIES, window)

    # " to " only counts as "X to DESTINATION" when the next word is not a verb.
    to_is_real_structure = False
    if to_idx != -1:
        tail_words = lower[to_idx + 4:].split()
        first_word = tail_words[0].strip(".,!?") if tail_words else ""
        to_is_real_structure = bool(first_word) and first_word not in TO_INFINITIVE_VERBS

    # A lone city goes to the slot being answered. Not used when the sentence has
    # "from"/"to" structure: in "berlin to delhi" the unsupported Delhi must be
    # rejected, not replaced by Berlin.
    if origin is None and destination is None and prefer and from_idx == -1 and not to_is_real_structure:
        preferred_list = SUPPORTED_DESTINATION_CITIES if prefer == "destination" else SUPPORTED_ORIGIN_CITIES
        single = next((c for c in preferred_list if c.lower() in lower), None)
        if single:
            if prefer == "destination":
                destination = single
            else:
                origin = single

    if origin is None:
        origin = next((c for c in SUPPORTED_ORIGIN_CITIES if c.lower() in lower and c != destination), None)
    if destination is None:
        destination = next((c for c in SUPPORTED_DESTINATION_CITIES if c.lower() in lower and c != origin), None)

    return origin, destination


def find_all_mentioned_cities_in_order(text: Text, cities: List[Text]) -> List[Text]:
    """Cities from the list that appear in the text, in the order the user wrote them."""
    lower = text.lower()
    positions = []
    for city in cities:
        idx = lower.find(city.lower())
        if idx != -1:
            positions.append((idx, city))
    positions.sort(key=lambda pair: pair[0])
    seen = set()
    ordered = []
    for _, city in positions:
        if city not in seen:
            seen.add(city)
            ordered.append(city)
    return ordered


def last_mentioned_city(text: Text, cities: List[Text]) -> Text:
    """The city from the list that appears last in the text, or None.

    Used for "forget Vienna, let's do Prague instead": the last city is the new
    answer, but the entity tagger sometimes picks the rejected one, so text
    position is more reliable.
    """
    lower = text.lower()
    best_idx, best_city = -1, None
    for c in cities:
        idx = lower.rfind(c.lower())
        if idx != -1 and re.search(rf"\b{re.escape(c.lower())}\b", lower) and idx > best_idx:
            best_idx, best_city = idx, c
    return best_city


def extract_extra_trip_facts(text: Text, exclude_slot: Text) -> Dict[str, Any]:
    """Pull the other trip slots out of one message ("800 euros, Berlin to Amsterdam in October").

    `exclude_slot` is the slot being asked right now; its raw answer is handled
    elsewhere. Only fills a slot when a known city, a 3+ digit number or a month
    is clearly present, using our own word lists and not the NLU entity spans.
    """
    extra: Dict[str, Any] = {}

    # Remove accents, and read the texting shortcut "frm" as "from".
    text = "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")
    text = re.sub(r"\bfrm\b", "from", text, flags=re.IGNORECASE)

    # A short mid-form reply ("Paris") answers the current question, not a bundle of facts. With no exclude_slot
    # (first message) short input is fine: "Berlin to Rome" is complete.
    word_count = len(text.split())
    has_number = bool(re.search(r"\d", text))
    if exclude_slot and word_count < 4 and not has_number:
        return extra

    origin, destination = find_origin_destination_in_text(text)
    if exclude_slot != "origin" and origin:
        extra["origin"] = origin
    if exclude_slot != "destination" and destination:
        extra["destination"] = destination

    if exclude_slot != "budget":
        # 3+ digits: shorter numbers are usually part of a date ("15-20 September").
        # A year inside a date phrase is skipped by position, not by value.
        year_span = _embedded_date_year_span(text)
        candidates = [
            m for m in re.finditer(r"\b\d{3,5}\b", text)
            if not (year_span and m.span() == year_span)
        ]
        if candidates:
            extra["budget"] = float(candidates[0].group(0))

    if exclude_slot != "travel_dates":
        phrase = extract_date_phrase(text)
        if phrase:
            extra["travel_dates"] = phrase

    return extra


def looks_like_trip_opener(text: Text) -> bool:
    """True when a message names 2+ trip facts, whatever intent the classifier chose."""
    if len((text or "").split()) < 4:
        return False
    facts = extract_extra_trip_facts(text, exclude_slot="")
    return len([k for k in ("origin", "destination", "budget", "travel_dates") if k in facts]) >= 2


# Checked in this order, so "balance carbon and price" is medium and "lowest carbon" is high.
_PRIORITY_PATTERNS = (
    ("medium", r"balanc|\bboth\b|\bmix|\bequal|middle|medium|in between|compromise"),
    ("low", r"price|cheap|budget|cost|\bsave\b|afford|\blow\b"),
    ("high", r"carbon|green|\beco|environment|sustainab|climate|lowest|\bhigh\b|\bskip\b|no preference|\bany(?:thing)?\b|don'?t mind|whatever|default|not sure"),
)


def parse_priority(text: Text):
    """"high" (lowest carbon), "medium" (balance) or "low" (best price) from a typed answer, else None.

    "skip" and "no preference" mean the default, lowest carbon.
    """
    lowered = (text or "").lower()
    for level, pattern in _PRIORITY_PATTERNS:
        if re.search(pattern, lowered):
            return level
    return None


_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90,
}
_OTHER_CURRENCY = re.compile(r"(\$|£|\b(?:dollars?|usd|pounds?|gbp|quid|bucks)\b)", re.IGNORECASE)


def parse_budget_text(raw):
    """Turn typed budgets ("600", "€600", "1.5k", "1,500", "five hundred") into (amount, note).

    Returns (None, None) if there is no usable number. `note` is set when another
    currency was used, because budgets are always treated as euros.
    """
    if isinstance(raw, (int, float)):
        return float(raw), None
    text = str(raw).strip().lower()
    note = None
    if _OTHER_CURRENCY.search(text):
        note = "I treat budgets as euros, so I've used that number as euros."
    text = re.sub(r"[€$£]|\b(?:euros?|eur|dollars?|usd|pounds?|gbp|quid|bucks)\b", " ", text).strip()
    # Numbers that are not budgets: negatives, phone-length runs, dates like 10/14, exponents.
    if text.startswith("-") or re.search(r"\d{8,}|\d[/:]\d|\de\d", text):
        return None, None
    if re.search(r"\d\.\d+\.\d", text):     # 1.234.567 / 15.10.2026: not a budget
        return None, None
    # European thousands: "1.200", "1 500", "1'500" -> 1200 / 1500 / 1500
    text = re.sub(r"(?<=\d)[' \u2019](?=\d{3}\b)", "", text)
    text = re.sub(r"\b(\d{1,3})\.(\d{3})\b(?!\.\d)", r"\1\2", text)
    between = re.findall(r"\d+(?:[.,]\d+)*", text)
    if "between" in text and len(between) >= 2:
        text = between[-1]          # "between 300 and 500" -> the ceiling, 500
    m = re.search(r"(\d+(?:[.,]\d+)*)\s*(k|thousand|grand)?\b", text)
    if m:
        num = m.group(1)
        if re.fullmatch(r"\d{1,3}(?:,\d{3})+", num):      # 1,500 -> thousands
            num = num.replace(",", "")
        else:                                                # 500,50 / 1.5 -> decimal
            num = num.replace(",", ".")
        try:
            value = float(num)
        except ValueError:
            return None, None
        value = value * 1000 if m.group(2) else value
        # "1.5" or "3.10" are more likely decimals or dates than a budget.
        return (value if 10 <= value <= 1_000_000 else None), note
    words = re.findall(r"[a-z]+", text)
    total, current, seen = 0, 0, False
    for w in words:
        if w in _NUMBER_WORDS:
            current += _NUMBER_WORDS[w]; seen = True
        elif w == "hundred" and seen:
            current = (current or 1) * 100
        elif w == "thousand" and seen:
            total += (current or 1) * 1000; current = 0
    if seen:
        return float(total + current), note
    return None, None
