"use strict";

// Inside the chat's overlay there is already an "Admin portal" title bar, so drop the brand header (see admin.css).
if (window.self !== window.top) document.documentElement.classList.add("embedded");

// User text (emails, messages, notes) is inserted with textContent only, never innerHTML,
// so nothing typed in the chat can run as script in the admin's browser.

const STATUS_LABEL = { new: "New", in_progress: "In progress", resolved: "Resolved" };
const PRIORITY_LABEL = { high: "Lowest carbon", medium: "Balance carbon and price", low: "Best price" };

const $ = (id) => document.getElementById(id);
const state = { status: "", query: "", selectedId: null, handovers: [], lastSnapshot: "" };

async function api(path, options = {}) {
  const headers = { "X-Requested-With": "goeco-admin" };
  if (options.body) headers["Content-Type"] = "application/json";
  const res = await fetch(path, { credentials: "same-origin", ...options, headers });
  if (res.status === 401 && path !== "/api/login") {
    showLogin();
    throw new Error("login required");
  }
  return res;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function formatTime(iso) {
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
}

function formatBudget(value) {
  if (value === null || value === undefined || value === "") return "";
  const n = Number(value);
  return isNaN(n) ? String(value) : "€" + n.toLocaleString();
}

function routeText(r) {
  const stops = [r.origin, r.destination].filter(Boolean).join(" → ");
  const extra = r.extra_stops ? ` (+ ${r.extra_stops})` : "";
  return stops ? stops + extra : "No trip details given";
}

/* ---------- views ---------- */

function showLogin() {
  $("dash-view").hidden = true;
  $("impact-view").hidden = true;
  $("tabs").hidden = true;
  $("topbar-actions").hidden = true;
  $("login-view").hidden = false;
  $("password").value = "";
  $("password").focus();
}

function showDashboard() {
  state.lastSnapshot = "";
  $("login-view").hidden = true;
  $("tabs").hidden = false;
  $("topbar-actions").hidden = false;
  showTab("requests");
}

function showTab(tab) {
  document.querySelectorAll("[data-tab]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.tab === tab)));
  $("dash-view").hidden = tab !== "requests";
  $("impact-view").hidden = tab !== "impact";
  if (tab === "impact") loadImpact();
  else loadList();
}

/* ---------- impact ---------- */

function statCard(value, label, detail) {
  const card = el("div", "stat");
  card.append(el("strong", "", value), el("span", "", label));
  if (detail) card.append(el("small", "muted", detail));
  return card;
}

function countList(title, rows) {
  const box = el("div", "impact-list");
  box.append(el("h3", "", title));
  const ul = el("ul");
  for (const [label, n] of rows) ul.append(el("li", "", `${label}: ${n}`));
  box.append(ul);
  return box;
}

async function loadImpact() {
  const d = await (await api("/api/impact")).json();
  const c = d.counts;
  const pct = (v) => (v === null ? "-" : v + "%");
  $("impact-stats").replaceChildren(
    statCard(pct(d.greener_rate), "picked the lower-carbon mode", `${d.greener_choices} of ${d.choices} who chose a mode`),
    statCard(`${d.kg_saved} kg`, "CO₂e saved by accepted suggestions", `${c.nudge_accepted} switch${c.nudge_accepted === 1 ? "" : "es"}`),
    statCard(pct(d.changed_plan_rate), "said the comparison changed their plan", `${d.feedback_total} answer${d.feedback_total === 1 ? "" : "s"}`)
  );
  $("impact-lists").replaceChildren(
    countList("Mode choices", [
      ["Picked the lower-carbon mode straight away", c.chose_greener],
      ["Switched after a suggestion", c.nudge_accepted],
      ["Kept the higher-carbon mode", c.nudge_declined],
      ["Suggestions shown", c.nudge_shown],
    ]),
    countList("\"Did this change your plan?\"", [["Yes", c.feedback_yes], ["A bit", c.feedback_somewhat], ["No", c.feedback_no]])
  );
}

/* ---------- list ---------- */

async function loadList() {
  const params = new URLSearchParams();
  if (state.status) params.set("status", state.status);
  if (state.query) params.set("q", state.query);
  const res = await api("/api/handovers?" + params);
  const data = await res.json();
  // Skip the redraw when nothing changed, so the 15 s refresh does not drop keyboard focus.
  const snapshot = JSON.stringify([state.status, state.query, data]);
  if (snapshot === state.lastSnapshot) return;
  state.lastSnapshot = snapshot;
  state.handovers = data.handovers;

  for (const [key, n] of Object.entries(data.counts)) {
    const badge = document.querySelector(`[data-count="${key}"]`);
    if (badge) badge.textContent = n;
  }
  renderList();
  // Keep the detail pane in sync if the open request is still listed.
  if (state.selectedId !== null) {
    const still = state.handovers.find((h) => h.id === state.selectedId);
    if (still) renderDetail(still, { keepEdits: true });
  }
}

function renderList() {
  const list = $("request-list");
  list.replaceChildren();
  $("empty-list").hidden = state.handovers.length > 0;
  $("empty-list").textContent =
    state.status || state.query
      ? "Nothing matches this filter."
      : "No handover requests yet. They appear here when a user asks for a human and gives an email.";

  for (const r of state.handovers) {
    const li = el("li", "request-item");
    const btn = el("button", "request-btn");
    btn.type = "button";
    if (r.id === state.selectedId) btn.setAttribute("aria-current", "true");

    const top = el("div", "request-top");
    top.append(el("span", "request-title", routeText(r)), el("span", `badge badge-${r.status}`, STATUS_LABEL[r.status]));
    btn.append(top, el("span", "request-sub", r.user_email || "no email"), el("span", "request-sub", formatTime(r.created_at)));
    btn.addEventListener("click", () => selectRequest(r.id));
    li.append(btn);
    list.append(li);
  }
}

/* ---------- detail ---------- */

async function selectRequest(id) {
  const res = await api(`/api/handovers/${id}`);
  if (!res.ok) return;
  state.selectedId = id;
  renderList();
  renderDetail(await res.json());
}

function addField(dl, label, value, wide) {
  if (!value) return;
  const wrap = el("div", "field" + (wide ? " wide" : ""));
  wrap.append(el("dt", "", label), el("dd", "", value));
  dl.append(wrap);
}

function renderDetail(r, { keepEdits = false } = {}) {
  $("detail-empty").hidden = true;
  $("detail").hidden = false;

  $("detail-heading").textContent = `Request #${r.id}`;
  $("detail-meta").textContent = `Received ${formatTime(r.created_at)} · session ${r.session_id || "unknown"}`;
  const badge = $("detail-badge");
  badge.className = `badge badge-${r.status}`;
  badge.textContent = STATUS_LABEL[r.status];

  const fields = $("detail-fields");
  fields.replaceChildren();
  addField(fields, "Email", r.user_email, true);
  addField(fields, "From", r.origin);
  addField(fields, "To", r.destination);
  addField(fields, "Extra stops", r.extra_stops);
  addField(fields, "Dates", r.travel_dates);
  addField(fields, "Budget", formatBudget(r.budget));
  addField(fields, "Priority", PRIORITY_LABEL[r.sustainability_level] || r.sustainability_level);
  addField(fields, "Why a human may help", r.flags, true);
  addField(fields, "Transport", r.transport_mode);
  addField(fields, "Last message", r.last_user_message, true);
  if (!fields.children.length || !(r.origin || r.destination || r.travel_dates || r.budget)) {
    addField(fields, "Trip details", "None given - the user asked for a human before planning a trip.", true);
  }

  if (!keepEdits) {
    $("status-select").value = r.status;
    $("notes").value = r.notes || "";
    $("save-status").textContent = "";
  }
  $("reply-link").href = r.user_email ? `mailto:${encodeURIComponent(r.user_email).replace("%40", "@")}` : "#";
  $("reply-link").hidden = !r.user_email;

  const transcript = $("transcript");
  transcript.replaceChildren();
  if (!r.transcript.length) {
    transcript.append(el("li", "muted", "No conversation was recorded."));
  }
  for (const m of r.transcript) {
    const li = el("li", `msg msg-${m.role}`);
    li.append(el("small", "", m.role === "user" ? "User" : "Bot"), document.createTextNode(m.text));
    transcript.append(li);
  }
}

async function saveChanges() {
  if (state.selectedId === null) return;
  $("save-status").textContent = "Saving...";
  const res = await api(`/api/handovers/${state.selectedId}`, {
    method: "PATCH",
    body: JSON.stringify({ status: $("status-select").value, notes: $("notes").value }),
  });
  if (!res.ok) {
    $("save-status").textContent = "Could not save - please try again.";
    return;
  }
  $("save-status").textContent = "Saved.";
  await loadList();
  renderDetail(await (await api(`/api/handovers/${state.selectedId}`)).json(), { keepEdits: true });
}

async function eraseRequest() {
  if (state.selectedId === null) return;
  if (!confirm("Permanently erase this request, including the user's email address? This cannot be undone.")) return;
  const res = await api(`/api/handovers/${state.selectedId}`, { method: "DELETE" });
  if (!res.ok) return;
  state.selectedId = null;
  $("detail").hidden = true;
  $("detail-empty").hidden = false;
  loadList();
}

/* ---------- wiring ---------- */

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const error = $("login-error");
  error.hidden = true;
  const res = await api("/api/login", { method: "POST", body: JSON.stringify({ password: $("password").value }) });
  if (res.ok) return showDashboard();
  const data = await res.json().catch(() => ({}));
  error.textContent = data.error || "Login failed.";
  error.hidden = false;
});

$("logout-btn").addEventListener("click", async () => {
  await api("/api/logout", { method: "POST", body: "{}" });
  state.selectedId = null;
  showLogin();
});

document.querySelectorAll("[data-tab]").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

document.querySelectorAll(".filters .chip").forEach((chip) =>
  chip.addEventListener("click", () => {
    document.querySelectorAll(".filters .chip").forEach((c) => c.setAttribute("aria-pressed", String(c === chip)));
    state.status = chip.dataset.status;
    loadList();
  })
);

let searchTimer;
$("search").addEventListener("input", (event) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    state.query = event.target.value.trim();
    loadList();
  }, 250);
});

$("save-btn").addEventListener("click", saveChanges);
$("delete-btn").addEventListener("click", eraseRequest);

// Pick up new requests without a manual refresh (only when logged in).
setInterval(() => {
  if (!$("dash-view").hidden) loadList().catch(() => {});
}, 15000);

(async () => {
  const res = await fetch("/api/me", { credentials: "same-origin" });
  const me = await res.json().catch(() => ({}));
  me.authenticated ? showDashboard() : showLogin();
})();
