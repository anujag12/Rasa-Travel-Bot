# Go-Eco Travel Advisor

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
| `actions/` | The custom action server, split into 11 modules. `actions.py` only imports them |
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
rasa test nlu --nlu data/nlu.yml --cross-validation --folds 5
rasa test core --stories tests/test_stories.yml
python tests/test_route_modes.py
python tests/test_weighted_route_pick.py
python tests/test_fallback_guard.py
python tests/test_transport_fallback.py  # also calls OpenCage

# Bot running (steps 1 and 2 above)
python tests/run_scenarios.py            # 82 scripted conversations, latency and a short load test

# Bot and admin portal running
python tests/test_admin_api.py           # add --lockout to also test the login rate limit
```

My results on the final build:

- Intent accuracy is 91.3% on 138 sentences that are not in the training data. Macro F1 is 0.911.
- `rasa test core` passes 100% on the training stories and on 31 held-out stories.
- All 82 scripted conversations pass.
- With one user, every turn answered in under 3 seconds. With 20 users at once the slowest turn took 3.6 to 8.1 seconds.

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
