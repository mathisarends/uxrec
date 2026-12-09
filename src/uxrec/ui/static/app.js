"use strict";

// --- Basics ------------------------------------------------------------------

const TOKEN = document.querySelector('meta[name="uxrec-token"]').content;
const $ = (id) => document.getElementById(id);

function h(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === false || value == null) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child == null || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

async function api(path, body) {
  const options = { headers: { "X-Uxrec-Token": TOKEN } };
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `${response.status} ${response.statusText}`);
  return data;
}

const pad = (n) => String(n).padStart(2, "0");
function clock(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${pad(Math.floor(s / 3600))}:${pad(Math.floor(s / 60) % 60)}:${pad(s % 60)}`;
}
function short(ms) {
  if (ms == null) return "–";
  const s = Math.round(ms / 1000);
  return s >= 3600 ? clock(ms) : `${pad(Math.floor(s / 60))}:${pad(s % 60)}`;
}
function bytes(n) {
  if (n == null) return "–";
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(2)} GB`;
  if (n >= 1024 ** 2) return `${(n / 1024 ** 2).toFixed(0)} MB`;
  return `${(n / 1024).toFixed(0)} KB`;
}
function ago(iso) {
  const minutes = Math.round((Date.now() - Date.parse(iso)) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 48 * 60) return `${Math.round(minutes / 60)} h ago`;
  return `${Math.round(minutes / 1440)} d ago`;
}
const timeOf = (iso) => (iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "–");
const num = (n) => (n == null ? "–" : Number(n).toLocaleString());
const signed = (n) => (n == null ? "–" : `${n >= 0 ? "+" : ""}${n} ms`);

// --- State -------------------------------------------------------------------

let view = location.hash === "#sessions" ? "sessions" : "record";
let last = null; // the last /api/state
let receivedAt = 0;
let system = [];
let seenJob = null;
let consentKey = "";
let touched = { pseudonym: false, start_url: false };
let stopArmed = null;

// --- Banner ------------------------------------------------------------------

function banner(kind, text) {
  const node = $("banner");
  node.className = `banner ${kind}`;
  node.replaceChildren(
    h("span", { class: `dot ${kind === "error" ? "error" : kind === "ok" ? "ok" : "warn"}` }),
    h("span", {}, text),
    h("button", { class: "close", title: "Dismiss", onclick: () => node.classList.add("hidden") }, "×"),
  );
}

function onJob(job) {
  if (!job || job.at === seenJob) return;
  const first = seenJob === null;
  seenJob = job.at;
  if (first && job.phase !== "running") return; // old news from before this page loaded
  if (job.phase === "failed") banner("error", job.message);
  else if (job.phase === "done" && job.kind === "stop") banner("ok", `Session saved: ${job.session}`);
  else if (job.phase === "done" && job.kind === "check") banner("ok", `Sync check: ${job.message}`);
  else if (job.phase === "done" && job.kind === "recover") banner("warn", job.message);
  if (job.kind === "start" && job.phase === "done") resetForm();
  if (job.kind === "check" && job.phase !== "running") loadSystem(true);
}

// --- Prepare -----------------------------------------------------------------

const form = $("start-form");

function resetForm() {
  form.consent_ref.value = "";
  for (const box of form.querySelectorAll('input[name="consent"]')) box.checked = false;
  touched.pseudonym = false;
}

function renderConsent(types) {
  const key = types.join(",");
  if (key === consentKey) return;
  consentKey = key;
  $("consent-boxes").replaceChildren(
    ...types.map((type) =>
      h("label", { class: "chip" }, h("input", { type: "checkbox", name: "consent", value: type }), type),
    ),
  );
}

function missing(prepare) {
  const checked = new Set([...form.querySelectorAll('input[name="consent"]:checked')].map((b) => b.value));
  const items = prepare.consent_types.filter((type) => !checked.has(type));
  if (!form.consent_ref.value.trim()) items.push("consent form reference");
  if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/.test(form.pseudonym.value.trim())) items.unshift("pseudonym");
  return items;
}

function renderPrepare(state) {
  const prepare = state.prepare;
  if (!prepare) {
    $("study-label").textContent = "";
    $("start-missing").textContent = `uxrec.toml: ${state.config_error}`;
    $("start-button").disabled = true;
    return;
  }
  $("study-label").textContent = [prepare.study, prepare.scenario].filter(Boolean).join(" · ") || "no study in uxrec.toml";
  if (!touched.pseudonym && document.activeElement !== form.pseudonym) form.pseudonym.value = prepare.pseudonym;
  if (!touched.start_url && document.activeElement !== form.start_url) form.start_url.value = prepare.start_url;
  renderConsent(prepare.consent_types);
  updateStartButton();
}

function updateStartButton() {
  const state = last;
  if (!state || !state.prepare) return;
  const starting = state.job && state.job.kind === "start" && state.job.phase === "running";
  const busy = state.job && state.job.phase === "running";
  const items = missing(state.prepare);
  const button = $("start-button");
  button.disabled = items.length > 0 || busy || !!state.recording;
  button.replaceChildren(...(starting ? [h("span", { class: "spinner" }), "Starting…"] : ["Launch Chrome & record"]));
  $("start-missing").textContent = starting
    ? state.job.message
    : items.length
      ? `Missing: ${items.join(", ")}`
      : `Ready · ${state.prepare.retention_days ?? "–"} days retention`;
}

form.addEventListener("input", (event) => {
  if (event.target.name in touched) touched[event.target.name] = true;
  updateStartButton();
});
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const body = {
    pseudonym: form.pseudonym.value,
    start_url: form.start_url.value,
    consent_ref: form.consent_ref.value,
    consent: [...form.querySelectorAll('input[name="consent"]:checked')].map((b) => b.value),
  };
  $("start-button").disabled = true;
  try {
    await api("/api/start", body);
    $("banner").classList.add("hidden");
  } catch (error) {
    banner("error", error.message);
  }
  poll();
});

function tile(check) {
  const node = h(
    "div",
    { class: `tile ${check.status === "error" ? "error" : ""}` },
    h(
      "div",
      { class: "tile-head" },
      h("span", { class: `dot ${check.status}` }),
      check.title,
      h("span", { class: "state" }, check.at ? ago(check.at) : { ok: "ready", warn: "check", error: "problem", off: "off" }[check.status]),
    ),
    h("div", { class: "value", title: check.value }, check.value),
    h("div", { class: "detail", title: check.detail }, check.detail),
  );
  return node;
}

async function loadSystem(refresh) {
  try {
    system = await api(`/api/system${refresh ? "?refresh=1" : ""}`);
  } catch (error) {
    system = [{ key: "api", title: "Console", status: "error", value: "unreachable", detail: error.message }];
  }
  $("system-grid").replaceChildren(...system.map(tile));
  renderPill();
}

$("check-button").addEventListener("click", async () => {
  try {
    await api("/api/check", {});
  } catch (error) {
    banner("error", error.message);
  }
  poll();
});

function statusDot(status) {
  const kind = { processed: "ok", finished: "ok", recording: "error", processing: "warn", partial: "warn", starting: "warn" }[status] || "error";
  return h("span", { class: "status" }, h("span", { class: `dot ${kind}` }), status);
}

async function processSession(id) {
  try {
    await api(`/api/sessions/${encodeURIComponent(id)}/process`, {});
    banner("ok", `Processing ${id}…`);
  } catch (error) {
    banner("error", error.message);
  }
  poll();
  if (view === "sessions") loadSessions();
}

function sessionActions(session, state) {
  const processing = (state.processing || []).includes(session.id) || session.status === "processing";
  const blocked = !!state.recording || ["recording", "starting"].includes(session.status);
  return [
    h(
      "button",
      { class: "btn small", disabled: processing || blocked, onclick: () => processSession(session.id) },
      processing ? "Processing…" : session.status === "processed" ? "Re-process" : "Process",
    ),
    h(
      "button",
      { class: "btn small", onclick: () => api(`/api/sessions/${encodeURIComponent(session.id)}/reveal`, {}).catch((e) => banner("error", e.message)) },
      "Open folder",
    ),
  ];
}

function renderLatest(state) {
  const session = state.latest;
  if (!session) {
    $("latest").replaceChildren(h("span", { class: "empty" }, `No sessions yet in ${state.sessions_dir}`));
    return;
  }
  const status = (state.processing || []).includes(session.id) ? "processing" : session.status;
  const ended = status === "partial" || status === "failed" || status === "crashed";
  const children = [
    h("span", { class: "id" }, session.id),
    statusDot(status),
    h("span", { class: "dim" }, short(session.duration_ms)),
    h("span", { class: "dim" }, `${num(session.counts.events)} events · ${num(session.counts.screenshots)} screenshots`),
    ended && h("span", { class: "dim", title: session.error || "" }, `ended: ${session.end_reason || "unknown"}`),
    h("span", { class: "spacer" }),
    ...sessionActions({ ...session, status }, state),
  ];
  $("latest").replaceChildren(...children.filter(Boolean));
}

// --- Recording ---------------------------------------------------------------

function liveTile(title, state, stateClass, value, line, detail) {
  return [
    h("div", { class: "tile-head" }, h("span", { class: `dot ${stateClass}` }), title, h("span", { class: `state ${stateClass}` }, state)),
    h("div", { class: "value" }, value),
    h("div", { class: "line" }, line),
    h("div", { class: "detail" }, detail),
  ];
}

function renderRecording(state) {
  const rec = state.recording;
  const starting = rec.status === "starting";
  const stopping = state.job && state.job.kind === "stop" && state.job.phase === "running";
  if (view === "record") $("crumb").textContent = rec.id;

  document.querySelector(".rec-head").classList.toggle("paused", starting || stopping);
  $("rec-meta").textContent = starting
    ? "Opening Chrome, starting the capture, showing the sync marker…"
    : [rec.pseudonym, `started ${timeOf(rec.started_at)}`, rec.start_host].filter(Boolean).join(" · ");

  const stop = $("stop-button");
  stop.disabled = starting || stopping;
  if (stopping) stop.replaceChildren(h("span", { class: "spinner" }), "Stopping…");
  else if (!stopArmed) stop.replaceChildren(h("span", { class: "square" }), "Stop");

  $("issues").replaceChildren(
    ...rec.issues.map((issue) => h("div", { class: `issue ${issue.level}` }, h("span", { class: `dot ${issue.level === "hint" ? "off" : issue.level}` }, ""), issue.text)),
  );

  const capture = rec.capture;
  const rate = capture.bytes_per_s != null ? `+${(capture.bytes_per_s / 1024 ** 2).toFixed(1)} MB/s` : "+– MB/s";
  const fps = capture.fps_measured != null ? `${capture.fps_measured.toFixed(0)} fps` : `${capture.fps} fps`;
  const [captureState, captureClass] =
    capture.alive === true ? ["recording", "ok"] : capture.alive === false ? ["stopped", "error"] : ["starting", "warn"];
  $("tile-video").replaceChildren(
    ...(capture.enabled
      ? liveTile("Screen recording", captureState, captureClass, bytes(capture.bytes), `${rate} · ${fps}`, `${capture.grabber || "capture"} · primary display · recording.mkv`)
      : liveTile("Screen recording", "off", "off", "–", "", "capture disabled")),
  );
  $("tile-audio").replaceChildren(
    ...(capture.audio
      ? liveTile("Microphone", captureState, captureClass, capture.mic || "default", "AAC · same file as video", "level is not metered live")
      : liveTile("Microphone", "off", "off", "no audio", "", "not part of this study")),
  );
  const browser = rec.browser;
  $("tile-browser").replaceChildren(
    ...liveTile(
      "Browser",
      rec.recorder_alive ? "connected" : "lost",
      rec.recorder_alive ? "ok" : "error",
      `${num(browser.events)} events`,
      `${browser.events_30s} in the last 30 s`,
      `${num(browser.screenshots)} screenshots · ${num(browser.network)} requests`,
    ),
  );

  $("statusbar").replaceChildren(
    h("span", {}, h("span", { class: `dot ${rec.recorder_alive ? "ok" : "error"}` }), `Chrome · CDP ${rec.recorder_alive ? "connected" : "lost"}`),
    h("span", {}, "Events (30 s) ", h("b", {}, browser.events_30s)),
    h("span", {}, "Screenshots ", h("b", {}, num(browser.screenshots))),
    h("span", {}, "Disk ", h("b", {}, `${(rec.disk_free / 1024 ** 3).toFixed(0)} GB`)),
    h("span", {}, h("span", { class: `dot ${rec.sync.shown ? "ok" : "warn"}` }), "Sync marker ", h("b", {}, rec.sync.shown ? "shown" : starting ? "…" : "missing")),
  );

  $("activity").replaceChildren(
    ...(browser.activity.length
      ? browser.activity.map((e) => h("li", {}, h("span", { class: "t" }, short(e.t)), h("span", { class: "type" }, e.type), h("span", { class: "text", title: e.text }, e.text || "–")))
      : [h("li", { class: "empty" }, "No browser events yet")]),
  );
  $("log").replaceChildren(
    ...rec.log.map((line) => {
      const match = line.match(/^\S+ (\d\d:\d\d:\d\d)[,.]\d+ (\w+) [\w.]+: (.*)$/);
      if (!match) return h("li", { title: line }, line);
      return h("li", { title: line }, h("span", { class: "ts" }, match[1]), " ", h("span", { class: `lvl ${match[2]}` }, match[2].padEnd(7)), " ", match[3]);
    }),
  );
}

$("stop-button").addEventListener("click", async () => {
  const button = $("stop-button");
  if (!stopArmed) {
    button.classList.add("armed");
    button.replaceChildren(h("span", { class: "square" }), "Click again to stop");
    stopArmed = setTimeout(() => {
      stopArmed = null;
      button.classList.remove("armed");
      if (last) render(last);
    }, 3000);
    return;
  }
  clearTimeout(stopArmed);
  stopArmed = null;
  button.classList.remove("armed");
  try {
    await api("/api/stop", {});
  } catch (error) {
    banner("error", error.message);
  }
  poll();
});

function tickTimer() {
  if (last && last.recording && last.recording.status === "recording") {
    $("timer").textContent = clock(last.recording.elapsed_ms + (performance.now() - receivedAt));
  } else {
    $("timer").textContent = "00:00:00";
  }
}
setInterval(tickTimer, 250);

// --- Sessions ----------------------------------------------------------------

async function loadSessions() {
  let sessions;
  try {
    sessions = await api("/api/sessions");
  } catch (error) {
    banner("error", error.message);
    return;
  }
  $("sessions-body").replaceChildren(
    ...(sessions.length
      ? sessions.map((s) =>
          h(
            "tr",
            {},
            h("td", {}, h("span", { class: "mono" }, s.id)),
            h("td", { title: s.error || s.end_reason || "" }, statusDot(s.status)),
            h("td", { class: "mono" }, short(s.duration_ms)),
            h("td", { class: "mono" }, num((s.counts || {}).events)),
            h("td", { class: "mono" }, signed(s.sync_offset_ms)),
            h("td", { class: s.expired ? "expired" : "dim" }, s.delete_after || "–", s.expired ? " · expired" : ""),
            h("td", { class: "actions" }, h("div", { class: "row-actions" }, ...sessionActions(s, last || {}))),
          ),
        )
      : [h("tr", {}, h("td", { class: "empty", colspan: 7 }, "No sessions yet"))]),
  );
}

// --- Frame -------------------------------------------------------------------

function renderPill() {
  const pill = $("health-pill");
  let kind = "ok";
  let text = "All systems ready";
  if (last && last.recording) {
    const levels = last.recording.issues.map((i) => i.level);
    kind = levels.includes("error") ? "error" : levels.includes("warn") ? "warn" : "ok";
    text = kind === "ok" ? "All systems healthy" : `${levels.filter((l) => l !== "hint").length} issue(s)`;
  } else if (system.length) {
    const errors = system.filter((c) => c.status === "error").length;
    const warnings = system.filter((c) => c.status === "warn").length;
    kind = errors ? "error" : warnings ? "warn" : "ok";
    text = errors ? `${errors} problem(s)` : warnings ? `${warnings} to check` : "All systems ready";
  }
  pill.replaceChildren(h("span", { class: `dot ${kind}` }), text);
}

function renderMachine(state) {
  $("machine-host").textContent = state.machine.host;
  $("machine-address").textContent = state.machine.address;
  const display = $("machine-display");
  if (state.displays === 1) {
    display.textContent = "One display: this window is recorded";
    display.className = "small warn-text";
  } else {
    display.textContent = state.displays ? `${state.displays} displays · console not recorded` : "";
    display.className = "small";
  }
}

function render(state) {
  renderMachine(state);
  onJob(state.job);
  const recording = !!state.recording;
  $("view-prepare").classList.toggle("hidden", view !== "record" || recording);
  $("view-recording").classList.toggle("hidden", view !== "record" || !recording);
  $("view-sessions").classList.toggle("hidden", view !== "sessions");
  $("sessions-dir").textContent = state.sessions_dir;
  if (view === "sessions") $("crumb").textContent = "Sessions";
  else if (!recording) $("crumb").textContent = "New recording";
  if (recording) renderRecording(state);
  else {
    renderPrepare(state);
    renderLatest(state);
  }
  $("check-button").disabled = recording || !!(state.job && state.job.phase === "running");
  const checking = state.job && state.job.kind === "check" && state.job.phase === "running";
  $("check-button").replaceChildren(...(checking ? [h("span", { class: "spinner" }), "Checking…"] : ["Run sync check"]));
  renderPill();
}

let polling = false;
async function poll() {
  if (polling) return;
  polling = true;
  try {
    const state = await api("/api/state");
    last = state;
    receivedAt = performance.now();
    render(state);
  } catch (error) {
    $("health-pill").replaceChildren(h("span", { class: "dot error" }), "Console offline");
  } finally {
    polling = false;
  }
}

function showView(name) {
  view = name;
  history.replaceState(null, "", name === "sessions" ? "#sessions" : "#");
  for (const button of document.querySelectorAll(".nav")) button.classList.toggle("active", button.dataset.view === name);
  if (view === "sessions") loadSessions();
  if (last) render(last);
}
for (const button of document.querySelectorAll(".nav")) {
  button.addEventListener("click", () => showView(button.dataset.view));
}

setInterval(poll, 1000);
setInterval(() => view === "sessions" && loadSessions(), 3000);
showView(view);
poll();
loadSystem(false);
