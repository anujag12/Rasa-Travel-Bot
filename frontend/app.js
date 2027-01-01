// Plain JavaScript chat widget for the Go-Eco Travel Advisor. It talks to Rasa's REST channel; no frameworks.

const RASA_URL = "http://localhost:5005/webhooks/rest/webhook";
const HISTORY_KEY = "goeco_trip_history";
const SENDER_KEY = "goeco_sender_id";
// The bot adds this button only to origin questions (actions/config.py: LOCATE_BUTTON). It never
// reaches Rasa - the click is caught below and runs browser geolocation locally instead.
const LOCATE_PAYLOAD = "__use_my_location__";

// Kept across reloads, so a refresh continues the same conversation (the trip history already survives a refresh).
function getOrCreateSenderId() {
  try {
    let id = localStorage.getItem(SENDER_KEY);
    if (!id) {
      id = "user-" + Math.random().toString(36).slice(2);
      localStorage.setItem(SENDER_KEY, id);
    }
    return id;
  } catch (err) {
    // localStorage can throw in private browsing; the chat then just won't survive a refresh.
    return "user-" + Math.random().toString(36).slice(2);
  }
}

let SENDER_ID = getOrCreateSenderId();

// Clear promises to wipe the conversation, so it also starts a new one on the server.
function rotateSenderId() {
  SENDER_ID = "user-" + Math.random().toString(36).slice(2);
  try {
    localStorage.setItem(SENDER_KEY, SENDER_ID);
  } catch (err) {
    // Not fatal: the new id just won't survive a refresh.
  }
}

const messagesEl = document.getElementById("messages");
const formEl = document.getElementById("chat-form");
const inputEl = document.getElementById("chat-input");
const handoverBanner = document.getElementById("handover-banner");
const handoverBtn = document.getElementById("handover-btn");
const backBtn = document.getElementById("back-btn");
const editBtn = document.getElementById("edit-btn");
const resetBtn = document.getElementById("reset-btn");
const clearHistoryBtn = document.getElementById("clear-history-btn");
const tripPanel = document.getElementById("trip-panel");
const layoutEl = document.querySelector(".layout");
const historyListEl = document.getElementById("trip-history");

// The action reads the dates entity as "dates", not "travel_dates" (the slot name). This bridges the two.
const SLOT_TO_ENTITY = { travel_dates: "dates" };

// Which trip slot a bot question asks for, found from its fixed wording. A custom payload cannot
// carry this: Rasa's REST channel sends text+buttons and custom data as separate messages.
const SLOT_QUESTION_MATCHERS = [
  { slot: "origin", test: (t) => t.includes("travelling from") },
  { slot: "destination", test: (t) => t.includes("like to travel?") },
  { slot: "travel_dates", test: (t) => t.includes("planning to travel") },
  { slot: "budget", test: (t) => t.includes("approximate budget") },
];

function detectSlotFromQuestion(text) {
  if (!text) return null;
  const match = SLOT_QUESTION_MATCHERS.find((m) => m.test(text));
  return match ? match.slot : null;
}

function addBubble(text, sender) {
  const bubble = document.createElement("div");
  bubble.className = `bubble ${sender}`;
  bubble.textContent = text;
  messagesEl.appendChild(bubble);
  scrollToBottom();
  return bubble;
}

// A small leaf badge instead of a plain text pill, for carbon (green/amber/red) and hotel impact (low/medium/high).
const LEAF_PATH = "M12 2C6 2 2 8 2 14c0 5 4 8 10 8s10-3 10-8C22 8 18 2 12 2Z";
const LEAF_FILL_COUNT = { green: 3, low: 3, amber: 2, medium: 2, red: 1, high: 1 };
const BAND_TIPS = {
  green: "Green: low emissions for this mode of travel (under 50 kg CO2e for ground transport, under 20 kg for flights).",
  amber: "Amber: moderate emissions (50-150 kg CO2e for ground transport, 20-100 kg for flights).",
  red: "Red: high emissions (over 150 kg CO2e for ground transport, over 100 kg for flights). Consider a lower-carbon option.",
  low: "Low impact stay: eco rating 4 or 5 out of 5.",
  medium: "Medium impact stay: eco rating 3 out of 5.",
  high: "Higher impact stay: eco rating below 3 out of 5.",
};
const CO2E_TIP = "CO2e (carbon dioxide equivalent) expresses all greenhouse gases as the amount of CO2 that would warm the planet by the same amount.";
const SOURCE_TIPS = {
  live: "Live: this figure came from the Climatiq emissions API.",
  estimated: "Estimated: our own formula (distance x an emissions factor for this mode), not a live measurement.",
};
const ECO_RATING_TIP = "Eco rating from 1 (basic) to 5 (best). Certifications are self-reported by the property and not independently audited by us.";

// Attributes that make an element a keyboard-focusable tooltip target. One shared floating
// tooltip is used, so cards in the scrolling chat cannot clip it.
function tipAttrs(text) {
  const safe = escapeHtml(text);
  return `data-tip="${safe}" tabindex="0" aria-label="${safe}"`;
}

const LEAF_COLOR_CLASS = { green: "leaf-green", low: "leaf-green", amber: "leaf-amber", medium: "leaf-amber", red: "leaf-red", high: "leaf-red" };

function leafMeter(category) {
  const filled = LEAF_FILL_COUNT[category] ?? 2;
  const colorClass = LEAF_COLOR_CLASS[category] ?? "leaf-amber";
  let leaves = "";
  for (let i = 0; i < 3; i++) {
    const cls = i < filled ? colorClass : "leaf-empty";
    leaves += `<svg class="leaf-icon ${cls}" viewBox="0 0 24 24" width="13" height="13"><path d="${LEAF_PATH}"/></svg>`;
  }
  const tip = BAND_TIPS[category] || "";
  return `<span class="leaf-meter ${escapeHtml(category)}" ${tip ? tipAttrs(tip) : ""}>${leaves}<span class="leaf-word">${escapeHtml(category)}</span></span>`;
}

// Once a button row is answered its buttons are disabled. Otherwise an old row stayed clickable, and
// a later tap was sent for whatever slot the form was asking. Back re-enables a row for editing.
function markAnswered(wrap) {
  wrap.dataset.editMode = "false";
  wrap.classList.add("answered");
  wrap.querySelectorAll("button").forEach((b) => {
    b.disabled = true;
  });
}

function addQuickReplies(buttons, slot) {
  const wrap = document.createElement("div");
  wrap.className = "quick-replies";
  if (slot) wrap.dataset.slot = slot;
  buttons.forEach((btn) => {
    const el = document.createElement("button");
    el.type = "button";
    el.textContent = btn.title;
    el.addEventListener("click", () => {
      if (btn.payload === LOCATE_PAYLOAD) {
        // Detects a city first, then asks to confirm it (see detectMyLocation below). No edit-mode
        // branch needed: it always ends by sending /modify_trip_slot, which works either way.
        detectMyLocation();
      } else if (wrap.dataset.editMode === "true" && wrap.dataset.slot) {
        // Back marks a past question's row with data-edit-mode. Send it through action_modify_trip_slot,
        // because the form has moved on and a plain message would answer the current question.
        submitFieldEdit(SLOT_TO_ENTITY[wrap.dataset.slot] || wrap.dataset.slot, btn.payload);
      } else {
        // A button can carry a follow-up (btn.then) that is sent silently once the first reply is in.
        sendMessage(btn.payload, btn.title).then(() => btn.then && sendMessage(btn.then, "", { silent: true }));
      }
      markAnswered(wrap);
    });
    wrap.appendChild(el);
  });
  messagesEl.appendChild(wrap);
  scrollToBottom();
  return wrap;
}

// "Back" goes one question back per click: it removes everything after that question and makes it
// live again. For a trip-slot question the buttons are rewired to correct that slot through
// action_modify_trip_slot (see addQuickReplies), since Rasa cannot undo actions that already ran.
const questionHistory = [];
let backStepIndex = -1;

function trackQuestion(entry) {
  questionHistory.push(entry);
  // Start at the question BEFORE this one. The current question is still live, so starting at the
  // newest one made the first Back click look like it did nothing.
  backStepIndex = questionHistory.length - 1;
}

function scrollToBottom() {
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

// After a full bot turn is rendered, scroll to the TOP of what arrived, so a long trip result does not leave
// the user at the last card. The scrollToBottom() calls while cards are built stay; this has the last word.
function scrollToStartOfElement(el) {
  if (!el) return;
  const containerRect = messagesEl.getBoundingClientRect();
  const elRect = el.getBoundingClientRect();
  messagesEl.scrollTop += elRect.top - containerRect.top;
}

// --- Structured cards, from the json_message payloads the actions send with their text. ---

const MODE_EMOJI = { train: "🚆", car: "🚗", flight: "✈️" };

function addRouteOptions(data) {
  const card = document.createElement("div");
  card.className = "result-card section-route";

  const rowsHtml = data.rows
    .map((r) => {
      const priceHtml = r.price_eur != null ? `<span class="rf-price">€${r.price_eur}</span>` : "";
      const isCelebrating = r.recommended && r.category === "green";
      const isAlert = r.category === "red";
      return `
      <div class="route-row ${r.recommended ? "is-recommended" : ""} ${isCelebrating ? "celebrate" : ""} ${isAlert ? "has-alert" : ""}">
        <span class="route-mode">${MODE_EMOJI[r.mode] || ""} ${escapeHtml(r.mode)}</span>
        <span class="route-figures">
          <span class="rf-carbon" ${tipAttrs(CO2E_TIP)}>${r.carbon_kg} kg CO₂e</span>
          ${priceHtml}
          <span class="rf-source ${r.source}" ${SOURCE_TIPS[r.source] ? tipAttrs(SOURCE_TIPS[r.source]) : ""}>${escapeHtml(r.source)}</span>
        </span>
        ${r.recommended ? '<span class="recommended-tag">Recommended</span>' : ""}
        ${isAlert ? '<span class="alert-tag">⚠️ High emissions</span>' : ""}
        ${leafMeter(r.category)}
      </div>`;
    })
    .join("");

  const recommended = data.rows.find((r) => r.recommended);

  card.innerHTML = `
    <h3>🌍 Your route — ${escapeHtml(data.origin)} → ${escapeHtml(data.destination)} · ${data.distance_km} km</h3>
    <div class="route-table">${rowsHtml}</div>
    ${recommended ? `<div class="route-why">${escapeHtml(data.why_recommended)}</div>` : ""}
    ${data.savings_text ? `<div class="route-savings">🌱 ${escapeHtml(data.savings_text)}</div>` : ""}
    ${data.equivalent_text ? `<div class="route-equivalent">${escapeHtml(data.equivalent_text)}</div>` : ""}
    ${data.unavailable_note ? `<div class="route-note">ℹ️ ${escapeHtml(data.unavailable_note)}</div>` : ""}
    <div class="card-disclaimer">Estimates, not exact measurements. Live flight price isn't date-matched. Ticket prices aren't available for train/car, only carbon estimates.</div>
  `;
  messagesEl.appendChild(card);
  scrollToBottom();
}

// "Getting around" card: live stop counts (OpenStreetMap) when available, plus a curated overview.
function addTransitCard(data) {
  const card = document.createElement("div");
  card.className = "result-card section-transit";
  let live = `<div class="card-disclaimer">Live stop data isn't available right now, so this is a general overview.</div>`;
  if (data.counts) {
    const c = data.counts;
    live = `
      <p class="transit-level level-${escapeHtml(data.level)}"><strong>${escapeHtml(data.level)}</strong> public transport within 1 km of the centre</p>
      <div class="transit-counts">
        <span>${c.rail + c.metro} rail/metro stops</span><span>${c.tram} tram stops</span><span>${c.bus} bus stops</span>
      </div>`;
  }
  const overview = data.systems
    ? `<p><strong>Systems:</strong> ${data.systems.map(escapeHtml).join(", ")}.</p><p><strong>Tickets:</strong> ${escapeHtml(data.tickets)}</p>`
    : "";
  card.innerHTML = `
    <h3>🚇 Getting around in ${escapeHtml(data.city)}</h3>
    ${live}
    ${overview}
    <p class="transit-tip">${escapeHtml(data.tip)}</p>
    ${data.counts ? `<div class="card-disclaimer">Stop counts from OpenStreetMap: a rough sign of coverage, not a timetable.</div>` : ""}
  `;
  messagesEl.appendChild(card);
  scrollToBottom();
}

function addOffsetCard(data) {
  const card = document.createElement("div");
  card.className = "result-card section-offset";
  const programsHtml = data.programs
    .map(
      (p) => `
      <div class="hotel-card">
        <div class="hotel-name"><span>${escapeHtml(p.name)}</span></div>
        <div class="hotel-meta">${escapeHtml(p.kind)} · about €${p.approx_cost_eur.toFixed(2)} for this trip</div>
        <div class="hotel-meta">${escapeHtml(p.why)}</div>
        <a class="offset-link" href="${escapeHtml(p.url)}" target="_blank" rel="noopener noreferrer">Visit ${escapeHtml(p.name)} (opens in a new tab)</a>
      </div>`
    )
    .join("");
  card.innerHTML = `
    <h3>🌱 Offsetting ${escapeHtml(data.carbon_kg)} <span ${tipAttrs(CO2E_TIP)}>kg CO₂e</span> — last resort</h3>
    <div class="hotel-cards">${programsHtml}</div>
    <div class="card-disclaimer">${escapeHtml(data.disclaimer)}</div>
  `;
  messagesEl.appendChild(card);
  scrollToBottom();
}

function addActivityCards(data) {
  const card = document.createElement("div");
  card.className = "result-card section-activities";

  const activitiesHtml = data.activities
    .map(
      (a) => `
      <div class="hotel-card">
        <div class="hotel-name"><span>${escapeHtml(a.name)}</span></div>
        <div class="hotel-meta">${escapeHtml(a.kind || "cultural")}</div>
      </div>`
    )
    .join("");

  card.innerHTML = `
    <h3>🎟️ Low-impact experiences in ${escapeHtml(data.destination)}</h3>
    <div class="hotel-cards">${activitiesHtml}</div>
  `;
  messagesEl.appendChild(card);
  scrollToBottom();
}

function addHotelCards(data) {
  const card = document.createElement("div");
  card.className = "result-card section-stays";

  const hotelsHtml = data.hotels
    .map(
      (h) => `
      <div class="hotel-card">
        <div class="hotel-name">
          <span>${escapeHtml(h.name)}</span>
          ${leafMeter(h.impact)}
        </div>
        <div class="hotel-meta">
          €${h.price_per_night}/night · <span ${tipAttrs(ECO_RATING_TIP)}>eco rating ${h.eco_rating}/5</span>
        </div>
        <span class="cert-tag">${escapeHtml(h.certification)}</span>
      </div>`
    )
    .join("");

  card.innerHTML = `
    <h3>🏨 Eco-friendly stays in ${escapeHtml(data.destination)}</h3>
    <div class="hotel-cards is-carousel" tabindex="0" role="group" aria-label="Eco-friendly hotels in ${escapeHtml(data.destination)}, scroll for more">${hotelsHtml}</div>
    ${data.disclaimer ? `<div class="card-disclaimer">${escapeHtml(data.disclaimer)}</div>` : ""}
  `;
  messagesEl.appendChild(card);
  scrollToBottom();
}

function addDatePicker() {
  const wrap = document.createElement("div");
  wrap.className = "date-picker";
  // min=today stops most accidental past dates. The server checks again (validate_travel_dates),
  // because typing or pasting can get around a date input.
  const todayIso = new Date().toISOString().slice(0, 10);
  wrap.innerHTML = `
    <div class="date-picker-row">
      <label>Start <input type="date" class="dp-start" min="${todayIso}" /></label>
      <label>End <input type="date" class="dp-end" min="${todayIso}" /></label>
    </div>
    <button type="button" class="dp-confirm">Use these dates</button>
  `;
  const startInput = wrap.querySelector(".dp-start");
  const endInput = wrap.querySelector(".dp-end");
  // Keep the End field's min at the Start date, so the picker never offers an end before the start.
  startInput.addEventListener("change", () => {
    if (startInput.value) endInput.min = startInput.value;
  });
  wrap.querySelector(".dp-confirm").addEventListener("click", () => {
    const start = startInput.value;
    const end = endInput.value;
    if (!start || !end) return;
    const label = `${start} to ${end}`;
    sendMessage(label, label);
  });
  messagesEl.appendChild(wrap);
  scrollToBottom();
}

// Kept in memory, so a finished trip can be saved to history without the backend knowing about it.
let currentTrip = {};

function updateTripSummary(data) {
  currentTrip = { ...currentTrip, ...data };
  document.getElementById("tf-origin").textContent = data.origin || "—";
  document.getElementById("tf-destination").textContent = data.destination || "—";
  document.getElementById("tf-dates").textContent = data.travel_dates || "—";
  document.getElementById("tf-budget").textContent = data.budget_display || (data.budget ? `€${data.budget}` : "—");
}

function escapeHtml(str) {
  const div = document.createElement("div");
  div.textContent = String(str ?? "");
  return div.innerHTML;
}

function maybeShowHandoverBanner(text) {
  // Match only the handover confirmation lines. The email prompt also says "human travel advisor"
  // and used to show the banner before anything was handed over.
  const lower = text.toLowerCase();
  if (lower.includes("i've passed this along") || lower.includes("i've let a human travel advisor know")) {
    handoverBanner.hidden = false;
  }
}

// --- Trip history sidebar (localStorage, per browser: there is no login). Shows a running carbon total. ---

function loadTripHistory() {
  try {
    return JSON.parse(localStorage.getItem(HISTORY_KEY) || "[]");
  } catch (err) {
    return [];
  }
}

function saveTripToHistory(record) {
  try {
    const history = loadTripHistory();
    history.unshift(record);
    localStorage.setItem(HISTORY_KEY, JSON.stringify(history.slice(0, 10)));
    renderTripHistory();
  } catch (err) {
    // localStorage can throw in private browsing. Saved trips are optional; never break the chat over them.
  }
}

function renderTripHistory() {
  const history = loadTripHistory();
  if (!history.length) {
    historyListEl.innerHTML = '<p class="trip-hint">Trips you complete will appear here.</p>';
    return;
  }
  const catEmoji = { green: "🌿", amber: "🟡", red: "🔴" };
  const cardsHtml = history
    .map(
      (t, i) => `
      <div class="trip-history-card cat-${t.category || "green"}" data-index="${i}" role="button" tabindex="0" aria-label="Reopen trip ${escapeHtml(t.origin)} to ${escapeHtml(t.destination)}">
        <div class="thc-route">${catEmoji[t.category] || "🌿"} ${escapeHtml(t.origin)} → ${escapeHtml(t.destination)}</div>
        <div class="thc-meta">${escapeHtml(t.travel_dates || "Flexible")} · ${t.carbon_kg} kg CO₂e</div>
      </div>`
    )
    .join("");
  const total = history.reduce((sum, t) => sum + (t.carbon_kg || 0), 0);
  historyListEl.innerHTML = `
    <div class="trip-history-list">${cardsHtml}</div>
    <div class="trip-history-total">Saved trips total: <strong>${Math.round(total)} kg CO₂e</strong></div>
  `;
}

// Reopening re-plans the trip live (the same route as Edit and Back), so the cards are fresh and not
// a stored snapshot that could differ from what the backend says today.
function replayHistoryTrip(record) {
  if (!record || !record.origin || !record.destination) return;
  const entities = { origin: record.origin, destination: record.destination };
  if (record.travel_dates) entities.dates = record.travel_dates;
  if (record.budget) entities.budget = String(record.budget);
  // /reopen_trip, not /modify_trip_slot: that one reports a diff and said "couldn't tell what" when the
  // conversation already matched the saved trip. Reopening should always show the trip.
  const payload = `/reopen_trip${JSON.stringify(entities)}`;
  sendMessage(payload, `Reopen: ${record.origin} → ${record.destination}`);
}

function handleHistoryCardActivate(target) {
  const card = target.closest(".trip-history-card");
  if (!card) return;
  const index = Number(card.dataset.index);
  const history = loadTripHistory();
  replayHistoryTrip(history[index]);
}

historyListEl.addEventListener("click", (event) => handleHistoryCardActivate(event.target));
historyListEl.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" && event.key !== " ") return;
  if (!event.target.closest(".trip-history-card")) return;
  event.preventDefault();
  handleHistoryCardActivate(event.target);
});

let thinkingEl = null;

function showThinking() {
  thinkingEl = document.createElement("div");
  thinkingEl.className = "thinking";
  thinkingEl.innerHTML = '<span class="dot"></span><span class="dot"></span><span class="dot"></span>';
  messagesEl.appendChild(thinkingEl);
  scrollToBottom();
}

function hideThinking() {
  if (thinkingEl) {
    thinkingEl.remove();
    thinkingEl = null;
  }
}

// A guard in code, not only the DOM `disabled` attribute: that starts at the `load` event, so an early message
// could beat /greet to the backend. Every call awaits this promise, except the bootstrap call itself (isBootstrap).
let bootstrapPromise = null;

async function bootstrapGreet() {
  const submitBtn = formEl.querySelector('button[type="submit"]');
  inputEl.disabled = true;
  if (submitBtn) submitBtn.disabled = true;
  bootstrapPromise = (async () => {
    try {
      await sendMessage("/greet", null, { silent: true, isBootstrap: true });
    } finally {
      inputEl.disabled = false;
      if (submitBtn) submitBtn.disabled = false;
    }
  })();
  return bootstrapPromise;
}

async function sendMessage(rawText, displayText, options = {}) {
  // Every non-bootstrap call waits for the greeting first; the disabled attribute is only a visual cue.
  if (!options.isBootstrap && bootstrapPromise) {
    await bootstrapPromise;
  }

  const text = rawText.trim();
  if (!text) return;

  // silent: true is for bootstrapping (page load, Reset): the bot introduces itself, and no fake
  // "Hi!" or "Reset" user bubble is shown.
  if (!options.silent) {
    addBubble(displayText || text, "user");
  }
  inputEl.value = "";
  showThinking();

  try {
    const response = await fetch(RASA_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sender: SENDER_ID, message: text }),
    });

    if (!response.ok) {
      throw new Error(`Server responded with ${response.status}`);
    }

    const botMessages = await response.json();
    hideThinking();
    const firstNewChildIndex = messagesEl.children.length;
    botMessages.forEach((msg) => {
      // One bot message can hold text, a card and buttons together ("Where are you travelling from?"
      // with city buttons), so render all three.
      let bubbleEl = null;
      if (msg.text) {
        bubbleEl = addBubble(msg.text, "bot");
        maybeShowHandoverBanner(msg.text);
      }

      const custom = msg.custom || msg.json_message;
      if (custom) {
        if (custom.type === "route_options") {
          addRouteOptions(custom);
          const recommended = custom.rows.find((r) => r.recommended);
          if (recommended && currentTrip.origin && currentTrip.destination) {
            saveTripToHistory({
              origin: custom.origin,
              destination: custom.destination,
              travel_dates: currentTrip.travel_dates,
              budget: currentTrip.budget,
              carbon_kg: recommended.carbon_kg,
              category: recommended.category,
            });
          }
        } else if (custom.type === "hotel_cards") addHotelCards(custom);
        else if (custom.type === "activity_cards") addActivityCards(custom);
        else if (custom.type === "offset_card") addOffsetCard(custom);
        else if (custom.type === "transit_card") addTransitCard(custom);
        else if (custom.type === "chat_reset") setTimeout(performReset, 400);
        else if (custom.type === "trip_summary") updateTripSummary(custom);
        else if (custom.type === "date_picker") addDatePicker();
      }

      if (msg.buttons && msg.buttons.length) {
        const slot = detectSlotFromQuestion(bubbleEl ? bubbleEl.textContent : msg.text);
        const wrapEl = addQuickReplies(msg.buttons, slot);
        // Each question with buttons is a stop Back can go to: the text bubble for scrolling and
        // highlighting, the button row for trimming and, for trip slots, edit mode.
        trackQuestion({ bubbleEl, wrapEl, slot: slot || null });
      }
    });
    scrollToStartOfElement(messagesEl.children[firstNewChildIndex]);
  } catch (err) {
    hideThinking();
    addBubble(
      "Sorry, I couldn't reach the Go-Eco server. Please check that Rasa and the action server are running.",
      "bot"
    );
    // A Retry button, so the user need not retype. It repeats the exact call (including silent), so a
    // retried bootstrap greeting stays silent too.
    const retryWrap = document.createElement("div");
    retryWrap.className = "quick-replies";
    const retryBtn = document.createElement("button");
    retryBtn.type = "button";
    retryBtn.textContent = "Retry";
    retryBtn.addEventListener("click", () => {
      retryWrap.remove();
      sendMessage(rawText, displayText, options);
    });
    retryWrap.appendChild(retryBtn);
    messagesEl.appendChild(retryWrap);
    scrollToBottom();
    console.error(err);
  }
}

formEl.addEventListener("submit", (event) => {
  event.preventDefault();
  sendMessage(inputEl.value);
});

handoverBtn.addEventListener("click", () => sendMessage("/request_human_advisor", "Talk to a human"));

// A small Yes/Cancel row inside the chat, for actions like Reset that do not need Rasa.
// It removes itself either way.
function addConfirmButtons(confirmLabel, onConfirm) {
  const wrap = document.createElement("div");
  wrap.className = "quick-replies";
  const yesBtn = document.createElement("button");
  yesBtn.type = "button";
  yesBtn.textContent = confirmLabel;
  yesBtn.addEventListener("click", () => {
    wrap.remove();
    onConfirm();
  });
  const cancelBtn = document.createElement("button");
  cancelBtn.type = "button";
  cancelBtn.textContent = "Cancel";
  cancelBtn.addEventListener("click", () => wrap.remove());
  wrap.appendChild(yesBtn);
  wrap.appendChild(cancelBtn);
  messagesEl.appendChild(wrap);
  scrollToBottom();
}

// The actual wipe and restart, shared by Reset (after its own confirmation) and Clear (which
// already asked), so there is no second prompt.
function performReset() {
  messagesEl.innerHTML = "";
  questionHistory.length = 0;
  backStepIndex = -1;
  currentTrip = {};
  updateTripSummary({ origin: null, destination: null, travel_dates: null, budget: null });
  tripPanel.hidden = true;
  editBtn.setAttribute("aria-expanded", "false");
  layoutEl.classList.remove("panel-open");
  handoverBanner.hidden = true;
  addBubble("Cleared! Let's start fresh.", "bot");
  // Same silent bootstrap as page load: Reset returns to the start and does not jump into trip_form.
  bootstrapGreet();
}

// "Reset" clears the chat on screen and restarts the trip. The saved trip history stays. It asks
// first, inside the chat (not a browser dialog), because the visible transcript cannot be recovered.
resetBtn.addEventListener("click", () => {
  addBubble("Clear this conversation and start fresh? Your saved trip history won't be affected.", "bot");
  addConfirmButtons("Yes, start fresh", performReset);
});

// "Back": one question back per click. It removes the answer and everything after the target
// question, and makes the question live again. For a trip-slot question the buttons switch to
// edit mode (see addQuickReplies) and correct that slot through action_modify_trip_slot.
backBtn.addEventListener("click", () => {
  if (backStepIndex <= 0) return;
  backStepIndex -= 1;
  const target = questionHistory[backStepIndex];
  if (!target) return;

  const anchor = target.wrapEl || target.bubbleEl;
  if (anchor) {
    while (anchor.nextSibling) {
      messagesEl.removeChild(anchor.nextSibling);
    }
  }
  // Trimmed questions no longer exist in the DOM, so drop them from the history too.
  questionHistory.length = backStepIndex + 1;

  if (target.slot && target.wrapEl) {
    target.wrapEl.dataset.editMode = "true";
    target.wrapEl.classList.remove("answered");
    target.wrapEl.querySelectorAll("button").forEach((b) => {
      b.disabled = false;
    });
  }

  const highlightEl = target.bubbleEl || target.wrapEl;
  if (highlightEl) {
    highlightEl.scrollIntoView({ block: "center", behavior: "smooth" });
    highlightEl.classList.add("back-highlight");
    setTimeout(() => highlightEl.classList.remove("back-highlight"), 1200);
  }
});

// "Clear" (trip-history sidebar) wipes the saved trips and starts a new conversation. It asks first,
// in the app: a native window.confirm() popup broke the visual style for the one destructive action.
const clearConfirmSlot = document.getElementById("clear-confirm-slot");

function closeClearConfirm() {
  clearConfirmSlot.innerHTML = "";
}

clearHistoryBtn.addEventListener("click", () => {
  if (clearConfirmSlot.childElementCount) {
    closeClearConfirm();
    return;
  }
  const wrap = document.createElement("div");
  wrap.className = "field-editor";
  wrap.innerHTML = `<div class="fe-label">Clear saved trips and the current chat? This can't be undone.</div>`;

  const options = document.createElement("div");
  options.className = "fe-options";
  const confirmBtn = document.createElement("button");
  confirmBtn.type = "button";
  confirmBtn.textContent = "Yes, clear everything";
  confirmBtn.addEventListener("click", () => {
    closeClearConfirm();
    try {
      localStorage.removeItem(HISTORY_KEY);
    } catch (err) {
      // localStorage can throw in private browsing; not fatal.
    }
    renderTripHistory();
    rotateSenderId();
    performReset();
  });
  options.appendChild(confirmBtn);
  wrap.appendChild(options);

  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "fe-cancel";
  cancel.textContent = "Cancel";
  cancel.addEventListener("click", closeClearConfirm);
  wrap.appendChild(cancel);

  clearConfirmSlot.appendChild(wrap);
});

// "Delete my chat data" asks first, then tells the bot to erase this conversation (and any advisor
// request) on the server. The next message starts a new chat under a new id.
const eraseBtn = document.getElementById("erase-btn");

async function performErase() {
  await sendMessage("/delete_my_data", "Delete my chat data");
  rotateSenderId();
  currentTrip = {};
  bootstrapGreet();
}

eraseBtn.addEventListener("click", () => {
  addBubble("Delete this conversation and any human-advisor request from the server? Trips saved in your browser stay.", "bot");
  addConfirmButtons("Yes, delete my data", performErase);
});

// "Edit" shows the trip panel. It starts hidden to keep the layout clean.
editBtn.addEventListener("click", () => {
  const isOpen = !tripPanel.hidden;
  tripPanel.hidden = isOpen;
  editBtn.setAttribute("aria-expanded", String(!isOpen));
  layoutEl.classList.toggle("panel-open", !isOpen);
});

renderTripHistory();

// --- Inline editing: the pencil on each trip-panel row opens an editor with the same city and budget
// lists the bot offers. It sends /modify_trip_slot{entity: value}, which skips NLU (like the
// "No budget limit" button), so an edit cannot be misclassified. ---

const ORIGIN_CITIES = [
  ["London", "🇬🇧"], ["Paris", "🇫🇷"], ["Berlin", "🇩🇪"],
  ["Amsterdam", "🇳🇱"], ["Rome", "🇮🇹"], ["Barcelona", "🇪🇸"],
];
const DESTINATION_CITIES = [
  ["Amsterdam", "🇳🇱"], ["Lisbon", "🇵🇹"], ["Vienna", "🇦🇹"], ["Copenhagen", "🇩🇰"],
  ["Rome", "🇮🇹"], ["Berlin", "🇩🇪"], ["Paris", "🇫🇷"], ["Barcelona", "🇪🇸"],
];

const editorSlot = document.getElementById("field-editor-slot");
let openField = null;

function closeFieldEditor() {
  editorSlot.innerHTML = "";
  if (openField) {
    const btn = document.querySelector(`.trip-field[data-field="${openField}"] .field-edit-btn`);
    if (btn) btn.setAttribute("aria-expanded", "false");
  }
  openField = null;
}

function submitFieldEdit(entity, value) {
  closeFieldEditor();
  const payload = `/modify_trip_slot{"${entity}": "${value.replace(/"/g, '\\"')}"}`;
  sendMessage(payload, value);
}

function renderCityEditor(entity, cities) {
  const wrap = document.createElement("div");
  wrap.className = "field-editor";
  wrap.innerHTML = `<div class="fe-label">Change ${entity}</div>`;
  const options = document.createElement("div");
  options.className = "fe-options";
  cities.forEach(([name, flag]) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = `${flag} ${name}`;
    btn.addEventListener("click", () => submitFieldEdit(entity, name));
    options.appendChild(btn);
  });
  wrap.appendChild(options);
  addCancelLink(wrap);
  return wrap;
}

function renderBudgetEditor() {
  const wrap = document.createElement("div");
  wrap.className = "field-editor";
  wrap.innerHTML = `<div class="fe-label">Change budget</div>`;
  const options = document.createElement("div");
  options.className = "fe-options";
  [["€500", "500"], ["€1000", "1000"], ["€2000", "2000"], ["No limit", "100000"]].forEach(([label, value]) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = label;
    btn.addEventListener("click", () => submitFieldEdit("budget", value));
    options.appendChild(btn);
  });
  wrap.appendChild(options);
  addCancelLink(wrap);
  return wrap;
}

function renderDatesEditor() {
  const wrap = document.createElement("div");
  wrap.className = "field-editor";
  wrap.innerHTML = `<div class="fe-label">Change dates</div>`;
  const options = document.createElement("div");
  options.className = "fe-options";
  ["This weekend", "In 2 weeks", "Next month", "Flexible dates"].forEach((label) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = label;
    btn.addEventListener("click", () => submitFieldEdit("dates", label));
    options.appendChild(btn);
  });
  wrap.appendChild(options);

  const customRow = document.createElement("div");
  customRow.style.marginTop = "8px";
  customRow.style.display = "flex";
  customRow.style.gap = "6px";
  const dateInput = document.createElement("input");
  dateInput.type = "text";
  dateInput.placeholder = "Or type e.g. 10 to 14 October";
  const goBtn = document.createElement("button");
  goBtn.type = "button";
  goBtn.textContent = "Set";
  goBtn.className = "btn btn-primary";
  goBtn.style.padding = "6px 12px";
  goBtn.style.fontSize = "0.78rem";
  goBtn.addEventListener("click", () => {
    if (dateInput.value.trim()) submitFieldEdit("dates", dateInput.value.trim());
  });
  customRow.appendChild(dateInput);
  customRow.appendChild(goBtn);
  wrap.appendChild(customRow);

  addCancelLink(wrap);
  return wrap;
}

function addCancelLink(wrap) {
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "fe-cancel";
  cancel.textContent = "Cancel";
  cancel.addEventListener("click", closeFieldEditor);
  wrap.appendChild(cancel);
}

document.querySelectorAll(".field-edit-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const field = btn.closest(".trip-field").dataset.field;
    if (openField === field) {
      closeFieldEditor();
      return;
    }
    closeFieldEditor();
    openField = field;
    btn.setAttribute("aria-expanded", "true");
    let editorEl;
    if (field === "origin") editorEl = renderCityEditor("origin", ORIGIN_CITIES);
    else if (field === "destination") editorEl = renderCityEditor("destination", DESTINATION_CITIES);
    else if (field === "budget") editorEl = renderBudgetEditor();
    else if (field === "dates") editorEl = renderDatesEditor();
    editorSlot.appendChild(editorEl);
  });
});

// --- One shared floating tooltip, shown on hover and keyboard focus for anything with data-tip.
// A CSS ::after per element would be clipped by the scrolling chat log. ---
const tooltipEl = document.createElement("div");
tooltipEl.className = "tooltip";
tooltipEl.setAttribute("role", "tooltip");
tooltipEl.hidden = true;
document.body.appendChild(tooltipEl);

function showTooltip(target) {
  const text = target.getAttribute("data-tip");
  if (!text) return;
  tooltipEl.textContent = text;
  tooltipEl.hidden = false;
  const rect = target.getBoundingClientRect();
  const tipRect = tooltipEl.getBoundingClientRect();
  let left = rect.left + rect.width / 2 - tipRect.width / 2;
  left = Math.max(8, Math.min(left, window.innerWidth - tipRect.width - 8));
  let top = rect.top - tipRect.height - 8;
  if (top < 8) top = rect.bottom + 8;
  tooltipEl.style.left = `${left}px`;
  tooltipEl.style.top = `${top}px`;
}
function hideTooltip() {
  tooltipEl.hidden = true;
}
["mouseover", "focusin"].forEach((evt) =>
  document.addEventListener(evt, (e) => {
    const t = e.target.closest && e.target.closest("[data-tip]");
    if (t) showTooltip(t);
  })
);
["mouseout", "focusout"].forEach((evt) =>
  document.addEventListener(evt, (e) => {
    if (e.target.closest && e.target.closest("[data-tip]")) hideTooltip();
  })
);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") hideTooltip();
});
messagesEl.addEventListener("scroll", hideTooltip);

// --- Privacy note (GDPR): dismissible, remembered per browser. ---
const PRIVACY_KEY = "goeco_privacy_dismissed";
const privacyNote = document.getElementById("privacy-note");
try {
  if (localStorage.getItem(PRIVACY_KEY) !== "1") privacyNote.hidden = false;
} catch (err) {
  privacyNote.hidden = false;
}
document.getElementById("privacy-dismiss").addEventListener("click", () => {
  privacyNote.hidden = true;
  try {
    localStorage.setItem(PRIVACY_KEY, "1");
  } catch (err) {
    // Not fatal: the note just shows again next visit.
  }
  inputEl.focus();
});
document.getElementById("privacy-ask").addEventListener("click", () => {
  sendMessage("/ask_data_privacy", "What data is stored?");
});

// --- "Use my location": browser geolocation -> nearest supported departure city. The coordinates stay
// in this function; the server only receives the city name, like the Edit buttons. ---
// About 160 cities with coordinates (city_coords.json, made once with OpenCage). If it cannot be
// loaded (for example the page is opened from disk) the six original departure cities are used.
const FALLBACK_CITIES = [
  ["London", 51.5074, -0.1278], ["Paris", 48.8566, 2.3522], ["Berlin", 52.52, 13.405],
  ["Amsterdam", 52.3676, 4.9041], ["Rome", 41.9028, 12.4964], ["Barcelona", 41.3851, 2.1734],
];
const MAX_NEAREST_KM = 60;
let knownCities = null;

async function loadKnownCities() {
  if (knownCities) return knownCities;
  try {
    const response = await fetch("city_coords.json");
    knownCities = await response.json();
  } catch (err) {
    knownCities = FALLBACK_CITIES;
  }
  return knownCities;
}

function haversineKm(lat1, lon1, lat2, lon2) {
  const toRad = (d) => (d * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a = Math.sin(dLat / 2) ** 2 + Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
  return 6371 * 2 * Math.asin(Math.sqrt(a));
}

function nearestCity(cities, lat, lon) {
  return cities
    .map(([name, clat, clon]) => ({ name, km: haversineKm(lat, lon, clat, clon) }))
    .sort((x, y) => x.km - y.km)[0];
}

async function offerLocationCity(lat, lon) {
  const nearest = nearestCity(await loadKnownCities(), lat, lon);
  if (nearest.km > MAX_NEAREST_KM) {
    addBubble(
      `The closest city I know is ${nearest.name}, about ${Math.round(nearest.km)} km away, so I won't guess - please type your departure city.`,
      "bot"
    );
    return;
  }
  addBubble(`Based on your location, you're near ${nearest.name} (about ${Math.round(nearest.km)} km). Use it as your starting point?`, "bot");
  const transit = `/ask_public_transport{"destination": "${nearest.name}"}`;
  addQuickReplies([
    // After the origin is set, the public transport card for that city follows on its own.
    { title: `Yes, from ${nearest.name}`, payload: `/modify_trip_slot{"origin": "${nearest.name}"}`, then: transit },
    { title: `Public transport in ${nearest.name}`, payload: transit },
    { title: "No, I'll choose", payload: "" },
  ]);
}

// Triggered by the "Use my location" quick-reply button on the origin question (see addQuickReplies).
function detectMyLocation() {
  if (!navigator.geolocation) {
    addBubble("Your browser doesn't support location lookup - please choose your departure city manually.", "bot");
    return;
  }
  addBubble("Checking your location (it stays in your browser)...", "bot");
  navigator.geolocation.getCurrentPosition(
    (pos) => offerLocationCity(pos.coords.latitude, pos.coords.longitude),
    () => addBubble("I couldn't get your location (permission denied or unavailable) - please choose your departure city manually.", "bot"),
    { timeout: 10000, maximumAge: 300000 }
  );
}

// The bot introduces itself on page load, silently. Called directly, not on window's "load" event: waiting for
// images and fonts would leave a gap with no guard. The script sits at the end of <body>, so the elements exist.
bootstrapGreet();
