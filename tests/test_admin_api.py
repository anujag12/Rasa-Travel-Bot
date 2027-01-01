"""Admin portal tests against the live stack (Rasa 5005, actions 5055, portal 8090); a real handover goes through the bot.

    venv/bin/python tests/test_admin_api.py            # all except lockout
    venv/bin/python tests/test_admin_api.py --lockout  # also trips the login rate limit (locks 127.0.0.1 for 60 s)
"""

import os
import sys
import time
import uuid
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

RASA = "http://localhost:5005/webhooks/rest/webhook"
ADMIN = "http://localhost:8090"
PASSWORD = os.environ["ADMIN_PASSWORD"]
HEADERS = {"X-Requested-With": "goeco-admin"}

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


def say(sender, text):
    return requests.post(RASA, json={"sender": sender, "message": text}, timeout=60).json()


anon = requests.Session()

# --- 0. The chat page may embed the portal, but arbitrary sites may not
csp = requests.get(f"{ADMIN}/").headers.get("Content-Security-Policy", "")
ancestors = next((p.strip() for p in csp.split(";") if p.strip().startswith("frame-ancestors")), "")
check("chat page origin may frame the portal", "http://localhost:8080" in ancestors, ancestors)
check("portal cannot be framed by just any site", "*" not in ancestors and "'none'" not in ancestors and "https:" not in ancestors.split(), ancestors)

# --- 1. Nothing is readable or writable without logging in
check("list needs login", anon.get(f"{ADMIN}/api/handovers").status_code == 401)
check("export needs login", anon.get(f"{ADMIN}/api/export.csv").status_code == 401)
check("patch needs login", anon.patch(f"{ADMIN}/api/handovers/1", json={"status": "resolved"}, headers=HEADERS).status_code == 401)
check("delete needs login", anon.delete(f"{ADMIN}/api/handovers/1", headers=HEADERS).status_code == 401)
check("impact needs login", anon.get(f"{ADMIN}/api/impact").status_code == 401)

# --- 2. Login behaviour
check("login without CSRF header rejected", anon.post(f"{ADMIN}/api/login", json={"password": PASSWORD}).status_code == 400)
check("wrong password rejected", anon.post(f"{ADMIN}/api/login", json={"password": "nope"}, headers=HEADERS).status_code == 401)
check("non-string password rejected", anon.post(f"{ADMIN}/api/login", json={"password": ["x"]}, headers=HEADERS).status_code == 401)

admin = requests.Session()
res = admin.post(f"{ADMIN}/api/login", json={"password": PASSWORD}, headers=HEADERS)
check("correct password accepted", res.status_code == 200)
cookie = res.headers.get("Set-Cookie", "")
check("session cookie is HttpOnly + SameSite=Strict", "HttpOnly" in cookie and "SameSite=Strict" in cookie, cookie)
check("no password in the cookie", PASSWORD not in cookie)

# --- 3. A real handover through the bot lands in the portal
sender = "admintest-" + uuid.uuid4().hex[:8]
say(sender, "I use a wheelchair and want to go from Berlin to Amsterdam in October with 700 euros")
say(sender, "skip")
say(sender, "<script>alert(1)</script> hello there")   # markup-shaped text must be stored as plain text
say(sender, "please let me talk to a human")
say(sender, "jamie.test@example.com")
time.sleep(1)
records = admin.get(f"{ADMIN}/api/handovers").json()["handovers"]
mine = next((r for r in records if r["session_id"] == sender), None)
check("handover from the bot appears in the portal", mine is not None)
if mine:
    check("record has the real email", mine["user_email"] == "jamie.test@example.com", mine["user_email"])
    check("record has trip details", (mine["origin"], mine["destination"]) == ("Berlin", "Amsterdam"), (mine["origin"], mine["destination"]))
    check("record has a conversation transcript", any(m["role"] == "user" for m in mine["transcript"]) and any(m["role"] == "bot" for m in mine["transcript"]))
    check("new records start as 'new'", mine["status"] == "new")
    check("record says why a human may help (wheelchair)", "accessibility needs" in (mine.get("flags") or ""), mine.get("flags"))
    check("record has the chosen priority", mine.get("sustainability_level") == "high", mine.get("sustainability_level"))
    hid = mine["id"]

    # --- 4. Update, filter, search, export
    res = admin.patch(f"{ADMIN}/api/handovers/{hid}", json={"status": "in_progress", "notes": "=HYPERLINK(\"http://x\")"}, headers=HEADERS)
    check("status + notes update", res.status_code == 200 and res.json()["status"] == "in_progress")
    check("invalid status rejected", admin.patch(f"{ADMIN}/api/handovers/{hid}", json={"status": "bogus"}, headers=HEADERS).status_code == 400)
    check("patch without CSRF header rejected", admin.patch(f"{ADMIN}/api/handovers/{hid}", json={"status": "new"}).status_code == 400)
    filtered = admin.get(f"{ADMIN}/api/handovers", params={"status": "in_progress"}).json()["handovers"]
    check("status filter works", any(r["id"] == hid for r in filtered) and all(r["status"] == "in_progress" for r in filtered))
    found = admin.get(f"{ADMIN}/api/handovers", params={"q": "jamie.test"}).json()["handovers"]
    check("search by email works", any(r["id"] == hid for r in found))
    check("search doesn't match unrelated text", not any(r["id"] == hid for r in admin.get(f"{ADMIN}/api/handovers", params={"q": "zzzqqq"}).json()["handovers"]))
    sqli = admin.get(f"{ADMIN}/api/handovers", params={"q": "' OR '1'='1"})
    check("SQL-injection-shaped search is harmless", sqli.status_code == 200 and not any(r["id"] == hid for r in sqli.json()["handovers"]))
    csv_text = admin.get(f"{ADMIN}/api/export.csv").text
    check("CSV export contains the request", "jamie.test@example.com" in csv_text)
    check("CSV neutralises spreadsheet formulas", "'=HYPERLINK" in csv_text and ",=HYPERLINK" not in csv_text)

    # --- 5. Erase
    check("erase works", admin.delete(f"{ADMIN}/api/handovers/{hid}", headers=HEADERS).status_code == 200)
    check("erased record is gone", admin.get(f"{ADMIN}/api/handovers/{hid}").status_code == 404)

# --- 5b. A user erasing their own chat also removes their advisor request
erase_sender = "admintest-" + uuid.uuid4().hex[:8]
say(erase_sender, "talk to a human")
say(erase_sender, "erase.test@example.com")
listed = lambda: any(r["session_id"] == erase_sender for r in admin.get(f"{ADMIN}/api/handovers").json()["handovers"])
check("advisor request exists before the user erases their chat", listed())
say(erase_sender, "delete my data")
check("erasing the chat removes the advisor request", not listed())

# --- 5c. Impact counters move with real chat choices, hold nothing personal, and survive a chat erase
impact = lambda: admin.get(f"{ADMIN}/api/impact").json()
before = impact()
impact_sender = "admintest-" + uuid.uuid4().hex[:8]
for msg in ["/plan_trip", "Berlin", "Paris", "no", "October", "1500", "skip"]:
    say(impact_sender, msg)
say(impact_sender, "I'd rather take the flight")
say(impact_sender, '/confirm_transport_choice{"transport_mode": "train"}')
say(impact_sender, "/impact_yes")
after = impact()
delta = lambda key: after["counts"][key] - before["counts"][key]
check("impact: suggestion shown, accepted and answered", (delta("nudge_shown"), delta("nudge_accepted"), delta("feedback_yes")) == (1, 1, 1), after["counts"])
check("impact: kg saved grows by the switch", after["kg_saved"] > before["kg_saved"], (before["kg_saved"], after["kg_saved"]))
check("impact: rates are percentages", after["greener_rate"] is not None and 0 <= after["greener_rate"] <= 100, after["greener_rate"])
check("impact: counters carry no session id", impact_sender not in str(after))
say(impact_sender, "delete my data")
check("impact: counters survive a chat erase (they are anonymous)", impact()["counts"]["nudge_accepted"] == after["counts"]["nudge_accepted"])

# --- 6. Logout ends the session
admin.post(f"{ADMIN}/api/logout", json={}, headers=HEADERS)
check("logout ends the session", requests.get(f"{ADMIN}/api/handovers", cookies=admin.cookies).status_code == 401)

# --- 7. Rate limit (opt-in: locks this machine out for a minute)
if "--lockout" in sys.argv:
    codes = [requests.post(f"{ADMIN}/api/login", json={"password": "wrong"}, headers=HEADERS).status_code for _ in range(7)]
    check("repeated wrong passwords get locked out (429)", 429 in codes, codes)
    good = requests.post(f"{ADMIN}/api/login", json={"password": PASSWORD}, headers=HEADERS).status_code
    check("even the right password is refused during lockout", good == 429, good)

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
