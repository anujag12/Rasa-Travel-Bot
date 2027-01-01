"""Reading dates from free text and rejecting past or reversed ones."""

import datetime
import re
from typing import Text

MONTH_NAMES = [
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
]

# Full names alone miss inputs like "12-18 Oct", so short forms need their own lookup.
MONTH_ABBREVIATIONS = {
    "jan": "january", "feb": "february", "mar": "march", "apr": "april",
    "jun": "june", "jul": "july", "aug": "august",
    "sep": "september", "sept": "september",
    "oct": "october", "nov": "november", "dec": "december",
}


_MONTH_RE = r"(?:" + "|".join(MONTH_NAMES + sorted(MONTH_ABBREVIATIONS, key=len, reverse=True)) + r")\.?"
_DAY_RE = r"\d{1,2}(?:st|nd|rd|th)?"
_COUNT_RE = r"(?:\d+|an?|one|two|three|four|five|six|seven|eight|nine|ten|(?:a\s+)?(?:couple(?:\s+of)?|few))"
_ABOUT_RE = r"(?:(?:about|around|roughly|approximately|maybe|perhaps|like|another|just|over|under)\s+)*"
_SPAN_RE = rf"{_ABOUT_RE}{_COUNT_RE}\s+(?:days?|weeks?|months?)"
# A start date counted from today: "in 2 weeks", "in about 3 weeks", "in a couple of months".
_RELATIVE_START_RE = rf"\bin\s+{_SPAN_RE}\b"
# The same thing said the other way round: "3 weeks from now".
_FROM_NOW_RE = rf"\b({_SPAN_RE})\s+from\s+(?:now|today)\b"
_DATE_PATTERNS = [
    # "10 to 14 October", "3rd to 5th of November", "15-20 September"
    rf"\b{_DAY_RE}\s*(?:-|to|until|till|through)\s*{_DAY_RE}\s*(?:of\s+)?{_MONTH_RE}\b",
    # "June 12 to June 20", "October 10-14"
    rf"\b{_MONTH_RE}\s+{_DAY_RE}(?:\s*(?:-|to|until|till)\s*(?:{_MONTH_RE}\s+)?{_DAY_RE})?\b",
    # "5 June", "5th of June"
    rf"\b{_DAY_RE}\s+(?:of\s+)?{_MONTH_RE}\b",
    # "early June", "the second week of April", "October"
    rf"\b(?:(?:early|mid|late|end of|beginning of|the (?:first|second|third|fourth|last) week of)\s+)?{_MONTH_RE}\b",
    # relative phrases
    r"\b(?:the weekend after next|(?:next|this)\s+(?:weekend|week|month|spring|summer|autumn|fall|winter)|tomorrow|flexible)\b",
]
_LEADING_FILLER = re.compile(r"^(?:in|on|for|around|about|from|at|of|during|sometime|maybe)\s+", re.IGNORECASE)


def clean_date_text(value: Text) -> Text:
    """Drop leading filler words: "in October" -> "October".

    "in about 3 weeks" keeps its "in": without it the summary said "for 3 weeks",
    which turned a start date into a trip length.
    """
    value = (value or "").strip(" ,.")
    relative = _relative_start(value)
    if relative:
        return relative
    while True:
        stripped = _LEADING_FILLER.sub("", value)
        if stripped == value:
            return value
        value = stripped


def _relative_start(text: Text):
    """A start date counted from today, always worded "in ...", or None."""
    match = re.search(_RELATIVE_START_RE, text, re.IGNORECASE)
    if match:
        return match.group(0)
    match = re.search(_FROM_NOW_RE, text, re.IGNORECASE)
    return f"in {match.group(1)}" if match else None


def extract_date_phrase(text: Text):
    """Best date phrase in the text, or None. Ranges are tried before a bare month."""
    for index, pattern in enumerate(_DATE_PATTERNS):
        match = re.search(pattern, text, re.IGNORECASE)
        if match and match.group(0).strip().lower() == "may" and text.strip().lower() != "may":
            # "may" is also a verb, so it only counts as a month with a nearby preposition or day.
            if not re.search(r"\b(?:in|on|of|during|until|by|for|early|mid|late|end of|every)\s+may\b|\bmay\s+\d|\d\s+may\b", text, re.IGNORECASE):
                continue
        if match:
            return match.group(0) if index == len(_DATE_PATTERNS) - 1 else clean_date_text(match.group(0))
    return _relative_start(text)


_MONTH_TO_NUM = {name: i + 1 for i, name in enumerate(MONTH_NAMES)}
for _abbr, _full in MONTH_ABBREVIATIONS.items():
    _MONTH_TO_NUM[_abbr] = _MONTH_TO_NUM[_full]


def _month_num(word: Text):
    return _MONTH_TO_NUM.get((word or "").lower().rstrip("."))


def _text_date_range_with_year(text: Text):
    """Find "10 to 14 October [2026]". Returns (start_day, end_day, month, year or None)."""
    m = re.search(
        rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s*(?:to|-|until|till|through)\s*"
        rf"(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH_RE})\b(?:\s+(\d{{4}}))?",
        text, re.IGNORECASE,
    )
    if not m:
        return None
    start_day, end_day, month_word, year = m.groups()
    month_num = _month_num(month_word)
    if not month_num:
        return None
    return int(start_day), int(end_day), month_num, (int(year) if year else None)


def _text_date_with_year(text: Text):
    """Find a single date with a year ("5 January 2020" or "January 5, 2020") as a date."""
    m = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH_RE})\s+(\d{{4}})\b", text, re.IGNORECASE)
    if m:
        day, month_word, year = m.groups()
    else:
        m = re.search(rf"\b({_MONTH_RE})\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", text, re.IGNORECASE)
        if not m:
            return None
        month_word, day, year = m.groups()
    month_num = _month_num(month_word)
    if not month_num:
        return None
    try:
        return datetime.date(int(year), month_num, int(day))
    except ValueError:
        return None


def _embedded_date_year_span(text: Text):
    """Position of a year inside a date phrase, so the budget parser won't read it as euros."""
    m = re.search(
        rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s*(?:to|-|until|till|through)\s*"
        rf"\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH_RE}\s+(\d{{4}})\b",
        text, re.IGNORECASE,
    )
    if not m:
        m = re.search(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH_RE}\s+(\d{{4}})\b", text, re.IGNORECASE)
    if not m:
        m = re.search(rf"\b{_MONTH_RE}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", text, re.IGNORECASE)
    return m.span(1) if m else None


def find_past_date_problem(text: Text):
    """Return a message if the dates are reversed or in the past, otherwise None.

    Checks calendar-picker dates (YYYY-MM-DD) and typed dates with a year. A reversed
    day range ("14 to 10 October") is wrong even without a year. A bare "October"
    has nothing concrete to compare, so it passes.
    """
    today = datetime.date.today()
    iso_dates = []
    for m in re.finditer(r"\b(\d{4})-(\d{2})-(\d{2})\b", text):
        try:
            iso_dates.append(datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            return "One of those dates doesn't exist on the calendar - please pick a real date."
    if iso_dates:
        if len(iso_dates) >= 2:
            start, end = iso_dates[0], iso_dates[1]
            if end < start:
                return "The end date is before the start date - please pick dates in the right order."
            if start < today:
                return "That start date is in the past - trips need to be planned for a future date."
            return None
        if iso_dates[0] < today:
            return "That date is in the past - trips need to be planned for a future date."
        return None

    range_info = _text_date_range_with_year(text)
    if range_info:
        start_day, end_day, month_num, year = range_info
        if year:
            try:
                start_date = datetime.date(year, month_num, start_day)
                end_date = datetime.date(year, month_num, end_day)
            except ValueError:
                return None
            if end_date < start_date:
                return "The end date is before the start date - please pick dates in the right order."
            if start_date < today:
                return "That start date is in the past - trips need to be planned for a future date."
            return None
        if end_day < start_day:
            return "The end date is before the start date - please pick dates in the right order."
        return None

    single_date = _text_date_with_year(text)
    if single_date and single_date < today:
        return "That date is in the past - trips need to be planned for a future date."
    return None
