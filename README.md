# Go-Eco Travel Advisor

| Version | What it is | Code |
|---|---|---|
| **Version 2** (you are here) | Improved after analysing 2,462 simulated chats | [version-2](https://github.com/anujag12/Rasa-Travel-Bot/tree/version-2) |
| Version 1 | The original chatbot | [version-1](https://github.com/anujag12/Rasa-Travel-Bot/tree/version-1) |

See how they compare: [Go-Eco Chatbot Analytics](https://github.com/anujag12/go-eco-chatbot-analytics)

A Rasa chatbot that helps a traveller plan a lower-carbon trip. It asks for the origin, destination, dates, budget and what matters most. Then it compares train, car and flight by carbon, suggests eco-hotels and activities, and hands the chat to a human advisor when a trip is too complex for a bot.

I built it for the MSc AI module Advanced Conversational UI Design and Chatbot Development. It runs on Rasa Open Source 3.6.21 with a plain HTML, CSS and JavaScript frontend.

## What it does

- Asks the trip questions one at a time and keeps the answers between turns (up to 3 destinations per trip).
- Shows a route card for train, car and flight. Each row is green, amber or red by carbon. The recommended row follows what matters most to the traveller: lowest carbon, a balance, or best price.
- Shows eco-hotels in a scrollable carousel, a few activities, and a carbon-offset card framed as a last resort.
- Finds the traveller's city with a "Use my location" button. The coordinates stay in the browser.
- Offers a human advisor for complex trips. The advisor reads the request, the trip details and the conversation in a small admin portal.
- Answers unclear messages with a two-stage fallback: a re-prompt with buttons first, then a human.
- Deletes a chat on request, and automatically after 30 days without activity.

## What changed in version 2

I tested version 1 with 100 simulated travellers (Locust, 2,462 chats), looked at where the chats went wrong, and changed the bot. Then I ran the same chats again on version 2.

- **More training phrases:** 868 different phrases instead of 517.
- **Three new topics:** bookings, practical questions (timetables, train prices, visas) and complaints. The bot now says what it cannot do and offers a human advisor.
- **Carbon questions get a direct answer.** "Which is greener from Paris to Berlin, train or plane?" gets a comparison without planning a trip. If a city is missing, the bot asks for it.
- **No assumed start city.** The bot no longer uses London when it does not know where the traveller starts.
- **Offline distances start at the real origin.** 157 cities now have offline coordinates, so Kyoto, Munich and Delhi work without API keys.
- **Side questions during a trip:** "thanks" or a hotel question is answered, and then the trip question is asked again.
- **Spelling mistakes in city names:** "Prais" is read as Paris.
- **Loose answers:** "after my exams" becomes flexible dates. "Not much, I'm a student" becomes a budget of €500, which the traveller can change.
- **Start dates stay start dates.** "In about 3 weeks" was confirmed as "for 3 weeks", as if it were the trip length. This happened in all 51 such trips in version 1 and in none of 46 in version 2. "In two weeks" and "3 weeks from now" also work.
- **No silent chats after repeated misunderstandings.**
- **Hotel questions** show hotels and no longer start a trip.

I also ran 300 chats with phrases written by a separate AI reviewer who had not seen the bot or its training data.

| Simulated chats | Version 1 | Version 2 |
|---|---|---|
| Traveller got what they came for | 87% | 96% |
| Question answered | 64% | 86% |
| Carbon question ended with a comparison (90 chats) | 22% | 53% |
| Offered a person when they asked for one | 83% | 100% |
| Left an email and were passed on to a person | 72% | 84% |
| Chat with no visible failure | 49% | 78% |
| Says it cannot do something, when it cannot | 21% | 75% |
| New wording understood | 63% | 76% |
| Separate reviewer: got what they came for | 68% | 83% |
| Separate reviewer: wording understood | 54% | 81% |

The travellers are simulated, so these numbers compare the two versions. They do not predict results with real users. Some of the simulated phrases were also used to train version 2. The "new wording" phrases were not, but I had seen them before I finished it. The separate reviewer's rows are the fairest test.

Still weak in version 2:

- Almost half of the carbon chats still end without a comparison.
- A carbon question needs a word such as "greener" or "CO2". The short form "Train or plane from Paris to Berlin?" starts a trip.
- Requests to change a trip are understood less often (49%, was 63%, about 55 messages). This could be chance.
- Requests for a person can be misread during a trip ("is there a staff member I can chat to").
- Hotel and activity questions in unusual words often start a trip. Only 6 of 11 of the reviewer's hotel chats worked (4 of 11 in version 1).
- Complaints and practical questions in new words are often missed.

Version 1 is still available under the tag `v1.0`.

## Requirements

- Python 3.10. It is the version I used and the one in the `Dockerfile`.
- Internet access for the first `rasa train`. It downloads about 270 MB of DistilBERT weights from Hugging Face.
- Free API keys, listed below. The bot still runs without them, using offline fallbacks.

## Setup

```bash
python3.10 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env     # then fill in your keys
rasa train
```

## Run

Open four terminals in this folder, each with the venv active.

```bash
# 1. Action server
rasa run actions

# 2. Rasa server with the REST API
MAX_NUMBER_OF_PREDICTIONS=20 rasa run --enable-api --cors "*"

# 3. Frontend, then open http://localhost:8080/index.html
python serve_frontend.py

# 4. Admin portal (optional), http://localhost:8090
python admin/server.py
```

Why `MAX_NUMBER_OF_PREDICTIONS=20`? A trip typed in one message chains 11 actions. Rasa stops at 10 by default, and the chat then goes silent for good.

The admin portal needs `ADMIN_PASSWORD` in `.env`. There is no default, and the portal refuses to start without one. It listens on 127.0.0.1 only. Click "Admin" in the chat header to open it inside the page.

## API keys

Put these in `.env`. Copy the names from `.env.example`.

| Variable | Used for | If it is missing |
|---|---|---|
| `CLIMATIQ_API_KEY` | Carbon figures for train and flight (free tier: 500 calls a month) | The bot uses an offline formula and says the figure is an estimate |
| `OPENCAGE_API_KEY` | Checking that a place is real, and distances (free tier: 2,500 requests a day) | The bot accepts the typed place and says it was not checked |
| `OPENTRIPMAP_API_KEY` | Activities and places of interest | The bot shows no activity card |
| `TRAVELPAYOUTS_API_KEY` | Flight prices | The bot says live flight data is not available |
| `ADMIN_PASSWORD` | Admin portal login | The portal does not start |
| `RETENTION_DAYS` | Days before an inactive chat is deleted (default 30, 0 turns it off) | Default is used |

Public transport stop counts come from OpenStreetMap Overpass. It needs no key.

## Project structure

| Path | What it holds |
|---|---|
| `domain.yml`, `config.yml` | Intents, slots, responses, forms, and the NLU pipeline and policies |
| `data/` | Training data (`nlu.yml`, `stories.yml`, `rules.yml`) and the curated JSON data (hotels, emission factors, cities) |
| `actions/` | The custom action server, split into 13 modules. `actions.py` only imports them |
| `nlu_components/` | Two custom NLU steps: a spelling corrector and a typed-reset command |
| `frontend/` | The chat page. `city_coords.json` holds the coordinates for the location button |
| `admin/`, `handover_store.py` | The admin portal and the SQLite store for hand-over requests |
| `serve_frontend.py` | A tiny static server for `frontend/`, with caching off |
| `tests/` | NLU and story tests, scripted conversations, unit tests |
| `tools/` | A script that rebuilds `frontend/city_coords.json` (needs OpenCage) |
| `architecture.png`, `architecture-diagram.html`, `NLU_COMPARISON.md` | The architecture diagram, and why the pipeline uses DistilBERT |

![Architecture](architecture.png)

The same diagram is in `architecture-diagram.html`.

## Tests

```bash
# No bot needed
python tests/check_overlap.py            # no test sentence appears in the training data
rasa test nlu --nlu tests/test_nlu.yml   # held-out NLU test
rasa test nlu --nlu tests/test_nlu_new_topics.yml   # held-out test of the newer topics
rasa test nlu --nlu data/nlu.yml --cross-validation --folds 5
rasa test core --stories tests/test_stories.yml
python tests/test_route_modes.py
python tests/test_weighted_route_pick.py
python tests/test_fallback_guard.py
python tests/test_city_facts.py
python tests/test_dates.py
python tests/test_transport_fallback.py  # also calls OpenCage

# Bot running (steps 1 and 2 above)
python tests/run_scenarios.py            # 91 scripted conversations, latency and a short load test
                                         # add --no-keys to skip the one that needs live flight prices

# Bot and admin portal running
python tests/test_admin_api.py           # add --lockout to also test the login rate limit
```

Version 1 and version 2 side by side (same machine):

| Test | Version 1 | Version 2 |
|---|---|---|
| Intent accuracy, 138 held-out sentences (mean of 3 trainings) | 89.9% | 92.8% |
| Intent accuracy, 52 sentences on the newer topics (mean of 3 trainings) | not tested, it lacks three of the topics | 73% |
| Held-out stories | 31 of 31 | 31 of 31 |
| Scripted conversations without API keys | 71 of 82 | 90 of 91 |
| Scripted conversations with API keys | not run | 90 of 90, before the start date fix |

The one failure without keys needs live flight prices. The 9 extra scripted conversations are new in version 2. All 87 unit tests pass. I did not run `test_admin_api.py`.

My version 1 results, from a fresh install and a fresh `rasa train` (Python 3.10, Rasa 3.6.21, macOS, no API keys set):

- Intent accuracy is 92.0% (127 of 138 sentences) on sentences that are not in the training data. Macro F1 is 0.922. DIET training is not deterministic, so another training run gives about 91% to 92% (an earlier build gave 91.3%).
- The `dates` entity has an F1 of 0.944. Entity micro F1 is 0.917.
- `rasa test core` passes 100% on the 31 held-out stories.
- `test_route_modes.py` (18 tests), `test_weighted_route_pick.py` (7) and `test_fallback_guard.py` (5) all pass. `check_overlap.py` finds 0 of 138 test sentences in the training data. I did not run `test_transport_fallback.py` or `test_admin_api.py`.
- 72 of the 82 scripted conversations pass. The 10 that fail cover places outside the curated data (Kyoto, Munich, Kazakhstan, France) and the flight-only and flight-price routes. I ran them without API keys and have not yet re-run them with keys, so I do not know if keys fix them.
- With one user, all 305 turns answered in under 3 seconds (median 0.06 s, slowest 0.27 s). With 20 users at once all 20 trips finished and the slowest turn took 2.9 s. These timings are without live API calls, which add delay. On an earlier build with live APIs the slowest turn took 3.6 to 8.1 seconds.

`NLU_COMPARISON.md` explains why the pipeline uses DistilBERT.

## Docker

The `Dockerfile` builds an image that runs the Rasa server. I have not built it, because Docker was not installed on my machine. Treat it as untested. Two things to know:

- Run `rasa train` first. The image copies the `models/` folder, and that folder is not in the repository.
- The action server is a second process (`rasa run actions`). `endpoints.yml` points to `http://localhost:5055/webhook`, so two containers need that URL changed.

## Limitations

- The hotel data is a small demo file: 11 hotels in 8 cities, with self-reported eco ratings. It is not a live listing.
- Carbon figures are estimates. Car always uses an offline formula, because the free Climatiq tier has no car factor.
- Public transport shows stop counts and a short overview. It does not show timetables.
- English only, and text only.
- I tested the bot myself. I did not run a study with other travellers.
- The admin portal has one shared password. It does not have per-advisor accounts.
- Trips are limited to cities the bot has data for. A longer itinerary goes to a human advisor.
