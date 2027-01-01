"""Dates typed as free text: a start date ("in about 3 weeks") must not become a trip length (no bot needed).

    venv/bin/python tests/test_dates.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions.dates import clean_date_text, extract_date_phrase  # noqa: E402

STARTS = {
    "in 2 weeks": "in 2 weeks",
    "In 2 weeks": "In 2 weeks",
    "in about 3 weeks": "in about 3 weeks",
    "in around 10 days": "in around 10 days",
    "in two weeks": "in two weeks",
    "in a month": "in a month",
    "in a couple of weeks": "in a couple of weeks",
    "in a few months": "in a few months",
    "in maybe 4 weeks": "in maybe 4 weeks",
    "3 weeks from now": "in 3 weeks",
    "about two weeks from today": "in about two weeks",
}
UNCHANGED = {
    "in October": "October",
    "around the first week of April": "the first week of April",
    "from 10 to 14 October": "10 to 14 October",
    "for 3 weeks in June": "June",
    "next month": "next month",
    "flexible": "flexible",
}

NOT_A_START = ["for 3 weeks", "3 weeks", "a week", "I live in a small town", "in a hurry", "in 5 cities"]

results = []


def check(name, got, expected):
    results.append(got == expected)
    print(f"{'PASS' if got == expected else 'FAIL'}  {name}" + ("" if got == expected else f"  (got {got!r}, expected {expected!r})"))


for typed, stored in STARTS.items():
    check(f"short answer '{typed}'", clean_date_text(typed), stored)
    check(f"inside a sentence '{typed}'", extract_date_phrase(f"I want to go to Rome {typed} please"), stored)
for typed, stored in UNCHANGED.items():
    check(f"as before '{typed}'", extract_date_phrase(typed), stored)
for typed in NOT_A_START:
    check(f"not a start date '{typed}'", extract_date_phrase(typed), None)

print(f"\n{sum(results)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)
