"""The action_default_fallback double-fire guard (no bot needed - see actions/interruptions.py:ran_already_this_turn).

Both a low-NLU-confidence trigger and Rasa's own low-Core-confidence trigger can call this same
action name in one turn; the guard must recognise a repeat within the turn and let a real new
miss through once a user message has come in between.

    venv/bin/python tests/test_fallback_guard.py
"""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions.interruptions import ran_already_this_turn  # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


def tracker_with(events):
    return SimpleNamespace(events=events)


NAME = "action_default_fallback"
action = lambda n=NAME: {"event": "action", "name": n}
user = lambda: {"event": "user", "text": "hello"}

check(
    "same turn, no user message since: recognised as a repeat",
    ran_already_this_turn(tracker_with([user(), action()]), NAME) is True,
)
check(
    "a new user message since: not a repeat",
    ran_already_this_turn(tracker_with([action(), user()]), NAME) is False,
)
check(
    "never fired before: not a repeat",
    ran_already_this_turn(tracker_with([user(), action("utter_greet")]), NAME) is False,
)
check(
    "empty history: not a repeat",
    ran_already_this_turn(tracker_with([]), NAME) is False,
)
check(
    "fired twice, both after the last user message: still a repeat",
    ran_already_this_turn(tracker_with([user(), action(), action("action_listen"), action()]), NAME) is True,
)

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
