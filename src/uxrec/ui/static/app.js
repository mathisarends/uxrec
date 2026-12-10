import { countLabel, language, selectLanguage, t, translatePage } from "./i18n.js";

const $ = (id) => document.getElementById(id);
const demo = location.pathname === "/demo" ? await import("./demo.js") : null;
const token = document.querySelector('[name="uxrec-token"]').content;
const form = $("start-form");
let state,
  receivedAt,
  sessions = [],
  listSignature,
  lastJob,
  stopId,
  reviewKey,
  refreshReview;
let offline = true,
  busy = false,
  loadingSessions = false,
  consentKey,
  systemLoaded = false;

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  node.append(...children.flat().filter((c) => c != null && c !== false));
  return node;
}
function icon(name, extra = "") {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg"),
    use = document.createElementNS(ns, "use");
  svg.setAttribute("class", "icon " + extra);
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", "/icons.svg#" + name);
  svg.append(use);
  return svg;
}
function badge(label, tone, symbol = "") {
  return el("span", { class: "chip " + tone }, symbol ? icon(symbol) : el("i", { class: "dot" }), label);
}
function setBadge(id, label, tone, symbol) {
  $(id).replaceChildren(badge(label, tone, symbol));
}
let bannerMessage = "";
function refreshBanner() {
  $("banner").textContent = typeof bannerMessage === "function" ? bannerMessage() : bannerMessage;
}
function notice(message, tone = "ok") {
  bannerMessage = message;
  $("banner").hidden = !message;
  $("banner").className = "notice " + tone;
  refreshBanner();
}
async function api(path, body) {
  if (demo) return demo.request(path, body);
  const options = {
    headers: { "X-Uxrec-Token": token, "Accept-Language": language },
    signal: AbortSignal.timeout(12000),
  };
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok)
    throw Error(response.status === 403 ? t("error.auth") : data.error || response.statusText);
  return data;
}
const number = (n) => Number(n).toLocaleString(language);
function clock(ms, full = false) {
  if (ms == null) return "–";
  const s = Math.max(0, Math.floor(ms / 1000)),
    pad = (n) => String(n).padStart(2, "0");
  return (
    (full || s >= 3600 ? pad(Math.floor(s / 3600)) + ":" : "") +
    pad(Math.floor(s / 60) % 60) +
    ":" +
    pad(s % 60)
  );
}
function size(n) {
  if (n == null) return "–";
  const gb = n >= 1024 ** 3;
  return (
    (n / 1024 ** (gb ? 3 : 2)).toLocaleString(language, { maximumFractionDigits: gb ? 1 : 0 }) +
    (gb ? " GB" : " MB")
  );
}
function date(iso, options = { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) {
  if (!iso) return "–";
  const d = new Date(iso);
  return Number.isNaN(+d) ? "–" : d.toLocaleString(language, options);
}
const eventKeys = {
  click: "event.click",
  navigate: "event.navigation",
  navigation: "event.navigation",
  select: "event.select",
  scroll: "event.scroll",
  key: "event.key",
  input: "event.input",
  type: "event.input",
  submit: "event.submit",
  done: "event.done",
};
const consentKeys = {
  screen: "consent.screen",
  audio: "live.mic",
  keystrokes: "consent.keystrokes",
  network: "consent.network",
  webcam: "consent.webcam",
};
const statuses = new Set([
  "processed",
  "finished",
  "partial",
  "failed",
  "crashed",
  "processing",
  "recording",
  "starting",
]);
const reasons = new Set([
  "display_changed",
  "capture_exited",
  "recorder_crashed",
  "chrome_exited",
  "interrupted",
]);
const statusName = (code) => (statuses.has(code) ? t("state." + code) : code);
const eventName = (code) => (Object.hasOwn(eventKeys, code) ? t(eventKeys[code]) : code);
const endReason = (code) => (reasons.has(code) ? t("end." + code) : "");
const pageTitles = { studio: "nav.studio", archiv: "nav.archive", diagnose: "nav.diagnostics" };
function displayName(id, fallback) {
  const match = /^DISPLAY(\d+)$/.exec(id);
  return match ? t("screens.name", { id: match[1] }) : fallback;
}
const sidebar = $("shell");
function collapse(value) {
  sidebar.classList.toggle("collapsed", value);
  $("toggle-nav").setAttribute("aria-expanded", String(!value));
  $("toggle-nav").setAttribute("aria-label", value ? t("nav.expand") : t("nav.collapse"));
}
collapse(localStorage.getItem("labrec.sidebar") === "collapsed");
$("toggle-nav").onclick = () => {
  const collapsed = !sidebar.classList.contains("collapsed");
  collapse(collapsed);
  localStorage.setItem("labrec.sidebar", collapsed ? "collapsed" : "expanded");
};
function route() {
  const [name, source, sid] = location.hash.slice(1).split("/");
  const page = Object.hasOwn(pageTitles, name) ? name : "studio";
  const detail = page === "archiv" && ["local", "archive"].includes(source) && !!sid;
  $("view-studio").hidden = page !== "studio" || !state;
  $("archive").hidden = page !== "archiv" || detail;
  $("diagnostics").hidden = page !== "diagnose";
  $("review").hidden = !detail;
  $("crumb").textContent = detail ? t("nav.reviewPath") : t(pageTitles[page]);
  document.title = "Labrec · " + (detail ? t("nav.review") : t(pageTitles[page]));
  for (const a of document.querySelectorAll(".nav")) {
    const active = a.dataset.view === page;
    a.classList.toggle("active", active);
    if (active) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  if (detail && state && reviewKey !== location.hash) openReview(source, sid);
  else if (!detail && reviewKey) {
    reviewKey = null;
    refreshReview = null;
    $("review-body").replaceChildren();
  }
  if (page === "diagnose" && state && !systemLoaded) loadSystem();
}
window.addEventListener("hashchange", route);
$("search").addEventListener("input", renderLists);

function sessionList(items, empty) {
  if (!items.length) return el("div", { class: "card empty" }, empty);
  const labels = [t("archive.recording"), t("archive.date"), t("archive.duration"), t("archive.status"), ""];
  const head = el(
    "div",
    { class: "list-row list-label", "aria-hidden": "true" },
    labels.map((s, i) => el("span", { class: i === 1 ? "date" : "" }, s)),
  );
  return el(
    "div",
    { class: "list" },
    head,
    items.map((s) => {
      const status = s.status,
        tone = ["processed", "finished"].includes(status) ? "ok" : status === "failed" ? "error" : "warn";
      const title = s.scenario || s.study || s.id;
      return el(
        "a",
        {
          class: "list-row",
          href: "#archiv/" + encodeURIComponent(s.source || "local") + "/" + encodeURIComponent(s.id),
          "aria-label": t("archive.open", { title, id: s.pseudonym || s.id }),
        },
        el(
          "span",
          { class: "session-cell" },
          cover(s),
          el(
            "span",
            {},
            el("strong", {}, title),
            el(
              "small",
              {},
              [s.pseudonym, s.study, s.source === "archive" && t("archive.external")]
                .filter(Boolean)
                .join(" · "),
            ),
          ),
        ),
        el("span", { class: "date" }, date(s.started_at)),
        el("span", { class: "duration" }, clock(s.duration_ms)),
        badge(statusName(status), tone, status === "processed" ? "check" : ""),
        icon("chevron", "row-arrow"),
      );
    }),
  );
}
function cover(s) {
  const box = el("span", { class: "cover" }, icon("film"));
  const url = demo
    ? s.cover || "/demo-cover-0.webp"
    : s.counts?.screenshots
      ? "/media/" + encodeURIComponent(s.source) + "/" + encodeURIComponent(s.id) + "/cover"
      : null;
  if (url) {
    const img = el("img", { src: url, alt: "", loading: "lazy", onerror: (e) => e.target.remove() });
    box.append(img);
  }
  return box;
}
function renderLists() {
  const items = sessions.filter((s) => !["starting", "recording"].includes(s.status));
  $("archive-count").textContent = String(items.length);
  $("library-total").textContent = countLabel("archive.sessions", items.length);
  const q = $("search").value.trim().toLocaleLowerCase(language);
  const filtered = items.filter((s) =>
    [s.id, s.study, s.scenario, s.pseudonym, statusName(s.status)]
      .join(" ")
      .toLocaleLowerCase(language)
      .includes(q),
  );
  $("archive-list").replaceChildren(sessionList(filtered, q ? t("archive.noMatch") : t("archive.empty")));
}
async function loadSessions() {
  if (loadingSessions) return;
  loadingSessions = true;
  try {
    sessions = await api("/api/sessions");
    const signature = JSON.stringify(sessions);
    if (signature !== listSignature) {
      listSignature = signature;
      renderLists();
    }
  } catch (e) {
    listSignature = null;
    $("archive-list").replaceChildren(el("p", { class: "empty" }, t("archive.error", { error: e.message })));
  } finally {
    loadingSessions = false;
  }
}

let previewSession, previewAt;
function screen(rec, fresh) {
  const box = $("screen-content"),
    frame = rec.preview;
  const hasFrame = rec.capture.enabled && (rec.demo_screen || frame?.jpeg);
  const current = hasFrame && fresh && Date.now() / 1000 - frame.at < 5;
  $("record-screen-label").textContent = displayName(
    rec.capture.display,
    rec.capture.display_label || t("live.screen"),
  );
  setBadge(
    "screen-status",
    !hasFrame ? t("live.noImage") : current ? t("live.live") : t("live.still"),
    current ? "ok" : "neutral",
  );
  $("screen-detail").textContent = current
    ? t("live.preview")
    : hasFrame
      ? t("live.lastImage")
      : t("live.pending");
  if (previewSession !== rec.id) {
    box.replaceChildren();
    previewAt = null;
    previewSession = rec.id;
  }
  if (!hasFrame) {
    box.textContent = rec.capture.enabled ? t("live.firstImage") : t("live.captureOff");
  } else if (rec.demo_screen) {
    if (!box.querySelector("iframe"))
      box.replaceChildren(
        el("iframe", {
          src: "/participant.html",
          "data-i18n-title": "live.demoScreen",
          title: t("live.demoScreen"),
          tabindex: "-1",
        }),
      );
    for (const animation of box.querySelector("iframe").contentDocument?.getAnimations() || []) {
      if (current && animation.playState === "paused") animation.play();
      if (!current && animation.playState !== "paused") animation.pause();
    }
  } else if (frame.at !== previewAt) {
    let img = box.querySelector("img");
    if (!img) {
      img = el("img", { "data-i18n-alt": "live.screenAlt", alt: t("live.screenAlt") });
      box.replaceChildren(img);
    }
    img.src = "data:image/jpeg;base64," + frame.jpeg;
    previewAt = frame.at;
  }
}
const bars = Array.from({ length: 40 }, () => el("i"));
$("wave").append(...bars);
function instruments(rec, connected) {
  const c = rec.capture,
    values = c.audio_levels || [];
  const measured = c.audio && connected && c.alive && values.length && Date.now() / 1000 - c.audio_at < 4;
  const peak = measured ? values.at(-1) : null;
  const silent = measured && Math.max(...values.slice(-10)) < -62;
  setBadge(
    "mic-state",
    !c.audio ? t("live.off") : !measured ? t("live.noLevel") : silent ? t("live.silence") : t("live.signal"),
    !c.audio ? "neutral" : !measured || silent ? "warn" : "ok",
  );
  $("mic-name").textContent = c.mic || (c.audio ? t("live.defaultMic") : t("live.audioOff"));
  $("level").textContent = (peak === null ? "–" : peak <= -90 ? "≤ −90" : number(Math.round(peak))) + " dBFS";
  bars.forEach((bar, i) => {
    const threshold = -60 + ((i + 1) * 60) / bars.length;
    bar.classList.toggle("on", measured && peak >= threshold);
  });
  $("file-rate").textContent =
    c.enabled && connected && c.bytes_per_s != null
      ? number(Math.round(c.bytes_per_s / 1024)) + " KB/s"
      : "–";
  const stopping = state.job?.kind === "stop" && state.job.phase === "running",
    starting = rec.status === "starting";
  const broken =
    !connected ||
    !rec.recorder_alive ||
    rec.issues.some((i) => i.level === "error") ||
    (c.enabled && c.alive === false);
  const status = !connected
    ? "live.offline"
    : stopping
      ? "live.saving"
      : starting
        ? "live.starting"
        : broken
          ? "live.check"
          : !c.enabled
            ? "live.eventsOnly"
            : c.alive !== true || c.bytes_per_s == null
              ? "live.checking"
              : "live.running";
  const running = status === "live.running";
  const tone = broken ? "error" : running ? "ok" : "neutral";
  setBadge("capture-state", t(status), tone);
  setBadge("session-badge", t(running ? "state.recording" : status), running ? "hot" : tone);
  $("stop-button").disabled = !connected || starting || stopping || stopPending;
  $("file-size").textContent = c.enabled ? size(c.bytes) : "–";
  $("fps").textContent =
    c.enabled && c.fps_measured != null && connected ? number(Math.round(c.fps_measured)) + " fps" : "–";
}
function tick() {
  const rec = state?.recording;
  if (!rec) return;
  const age = performance.now() - receivedAt;
  const fresh = !offline && age < 4500;
  $("timer").textContent = clock(rec.elapsed_ms + (fresh && rec.status === "recording" ? age : 0), true);
  if (!fresh) {
    screen(rec, false);
    instruments(rec, false);
  }
}
setInterval(tick, 500);
function renderRecording(rec) {
  $("studio-title").textContent = rec.scenario || t("live.session", { id: rec.pseudonym || rec.id });
  const started =
    rec.started_at &&
    new Date(rec.started_at).toLocaleTimeString(language, { hour: "2-digit", minute: "2-digit" });
  $("session-meta").textContent = [
    rec.pseudonym && t("live.participant", { id: rec.pseudonym }),
    started && t("live.started", { time: started }),
    rec.start_host,
  ]
    .filter(Boolean)
    .join("  ·  ");
  const issues = rec.issues.map((i) => el("div", { class: "issue " + i.level }, i.text));
  if (state.displays === 1 && rec.capture.enabled)
    issues.push(el("p", { class: "issue" }, t("screens.shared")));
  $("issues").replaceChildren(...issues);
  screen(rec, true);
  instruments(rec, true);
  tick();
  $("event-count").textContent = number(rec.browser.events);
  const recent = rec.browser.activity.slice(-4).reverse();
  $("activity").replaceChildren(
    ...(recent.length
      ? recent.map((e) =>
          el(
            "li",
            {},
            el("time", {}, clock(e.t)),
            el("div", {}, el("strong", {}, eventName(e.type)), el("small", {}, e.text || "")),
          ),
        )
      : [el("li", { class: "muted" }, t("live.noEvents"))]),
  );
  if (!$("diagnostics").hidden) {
    $("log").replaceChildren(...rec.log.map((s) => el("li", {}, s)));
    $("diag-stats").textContent = [
      countLabel("diag.events", rec.browser.events),
      countLabel("diag.shots", rec.browser.screenshots),
      t("diag.free", { size: size(rec.disk_free) }),
      t(rec.sync.shown ? "diag.syncShown" : "diag.syncPending"),
    ].join(" · ");
  }
}
$("expand").onclick = async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await $("screen-card").requestFullscreen();
  } catch (e) {
    notice(e.message, "error");
  }
};
function fullscreenLabel() {
  const label = document.fullscreenElement ? t("live.exitFullscreen") : t("live.fullscreen");
  $("expand").setAttribute("aria-label", label);
  $("expand").title = label;
}
document.addEventListener("fullscreenchange", fullscreenLabel);

function resetForm() {
  form.reset();
  screenSignature = undefined;
  delete form.pseudonym.dataset.edited;
  delete form.start_url.dataset.edited;
}
let recordDisplay, studioDisplay, screenSignature;
function prepareScreens(p) {
  const fieldset = $("presenter-screens");
  const screens = state.screens || [];
  fieldset.hidden = fieldset.disabled = !p?.consent_types.includes("screen") || state.screens == null;
  if (fieldset.hidden) return;
  const primary = screens.find((s) => s.primary) || screens[0];
  recordDisplay ??= ["primary", "all", undefined].includes(p.display) ? primary?.id : p.display;
  const other = screens.find((s) => s.id !== recordDisplay);
  studioDisplay ??= other?.id || recordDisplay;
  if (other && studioDisplay === recordDisplay) studioDisplay = other.id;
  const signature = JSON.stringify([language, screens, recordDisplay, studioDisplay, state.managed_window]);
  if (signature === screenSignature) return;
  screenSignature = signature;
  for (const [select, selected] of [
    [form.record_display, recordDisplay],
    [form.studio_display, studioDisplay],
  ]) {
    const options = screens.map((s) => {
      const disabled = select === form.studio_display && screens.length > 1 && s.id === recordDisplay;
      const label =
        displayName(s.id, s.label) +
        " · " +
        s.width +
        " × " +
        s.height +
        (s.primary ? " · " + t("screens.primary") : "");
      return el("option", { value: s.id, disabled }, label);
    });
    const available = screens.some((s) => s.id === selected);
    if (!available) options.unshift(el("option", { value: "", disabled: true }, t("screens.chooseAgain")));
    select.replaceChildren(...options);
    select.value = available ? selected : "";
  }
  const target = screens.find((s) => s.id === studioDisplay);
  $("screen-hint").textContent =
    !target || !form.record_display.value
      ? t("screens.changed")
      : screens.length === 1
        ? t("screens.extend")
        : demo
          ? t("screens.demo")
          : state.managed_window
            ? t("screens.managed")
            : t("screens.manual", { display: displayName(target.id, target.label) });
}
function updateForm() {
  const p = state?.prepare;
  const missing =
    !p ||
    !p.retention_days ||
    !form.checkValidity() ||
    !form.consent_ref.value.trim() ||
    !!form.querySelector('[name="consent"]:not(:checked)');
  $("start-button").disabled = missing || offline || state?.job?.phase === "running";
  $("prepare-msg").textContent =
    state?.config_error ||
    (state?.job?.phase === "running"
      ? state.job.message
      : !p?.retention_days
        ? t("setup.retention")
        : !$("presenter-screens").disabled && (!form.record_display.value || !form.studio_display.value)
          ? t("setup.missingScreens")
          : missing
            ? t("setup.missingConsent")
            : t("setup.ready"));
}
form.oninput = (e) => {
  if (e.target.name) e.target.dataset.edited = "1";
  if (e.target === form.record_display) {
    const previous = recordDisplay;
    recordDisplay = e.target.value;
    if (studioDisplay === recordDisplay)
      studioDisplay = state.screens.some((s) => s.id === previous) ? previous : undefined;
    prepareScreens(state.prepare);
  } else if (e.target === form.studio_display) {
    studioDisplay = e.target.value;
    prepareScreens(state.prepare);
  }
  updateForm();
};
function prepare() {
  $("studio-title").textContent = t("setup.title");
  setBadge("session-badge", t("state.ready"), "neutral");
  const p = state.prepare;
  $("session-meta").textContent = p?.study || t("setup.new");
  $("issues").replaceChildren(
    ...(state.displays === 1 && p?.consent_types.includes("screen")
      ? [el("p", { class: "issue" }, t("screens.shared"))]
      : []),
  );
  prepareScreens(p);
  if (p) {
    for (const k of ["pseudonym", "start_url"])
      if (!form[k].dataset.edited && document.activeElement !== form[k]) form[k].value = p[k] || "";
    const key = p.consent_types.join();
    if (key !== consentKey) {
      consentKey = key;
      $("consent-boxes").replaceChildren(
        ...p.consent_types.map((type) =>
          el(
            "label",
            {},
            el("input", { type: "checkbox", name: "consent", value: type }),
            el("span", { "data-i18n": consentKeys[type] }, t(consentKeys[type] || type)),
          ),
        ),
      );
    }
  }
  updateForm();
}
async function loadSystem(refresh = false) {
  systemLoaded = true;
  try {
    const requestedLanguage = language;
    const checks = await api("/api/system" + (refresh ? "?refresh=1" : ""));
    if (requestedLanguage !== language) return;
    $("system-grid").replaceChildren(
      ...checks.map((c) =>
        el(
          "div",
          {},
          el("b", {}, c.title),
          el("span", { class: "check-" + c.status }, c.value),
          el("small", {}, c.detail || ""),
        ),
      ),
    );
  } catch (e) {
    $("system-grid").textContent = e.message;
  }
}
form.onsubmit = async (e) => {
  e.preventDefault();
  if ($("start-button").disabled) return;
  $("start-button").disabled = true;
  try {
    await api("/api/start", {
      pseudonym: form.pseudonym.value.trim(),
      start_url: form.start_url.value.trim(),
      consent_ref: form.consent_ref.value.trim(),
      consent: new FormData(form).getAll("consent"),
      ...($("presenter-screens").disabled
        ? {}
        : {
            record_display: form.record_display.value,
            studio_display: form.studio_display.value,
          }),
    });
    notice("");
    await poll();
  } catch (err) {
    notice(err.message, "error");
    updateForm();
  }
};
$("check-button").onclick = async () => {
  try {
    await api("/api/check", {});
    await poll();
  } catch (e) {
    notice(e.message, "error");
  }
};
let stopPending = false;
let confirmedStop = null;
$("stop-button").onclick = () => {
  if (!state?.recording) return;
  stopId = state.recording.id;
  $("stop-copy").textContent = t("stop.copy", { id: state.recording.pseudonym });
  $("stop-dialog").showModal();
};
$("keep").onclick = () => $("stop-dialog").close();
$("confirm-stop").onclick = async () => {
  if (stopPending || state?.recording?.id !== stopId) return;
  stopPending = true;
  $("confirm-stop").disabled = true;
  $("stop-button").disabled = true;
  try {
    confirmedStop = stopId;
    await api("/api/stop", { session: stopId });
    await poll();
  } catch (e) {
    confirmedStop = null;
    notice(e.message, "error");
  } finally {
    stopPending = false;
    $("confirm-stop").disabled = false;
    $("stop-dialog").close();
  }
};

function render() {
  const rec = state.recording;
  const study = rec?.study || state.prepare?.study || t("nav.lab");
  $("study-name").textContent = $("crumb-study").textContent = study;
  $("study-initial").textContent = study.charAt(0).toUpperCase();
  $("check-button").disabled = !!rec || state.job?.phase === "running";
  $("check-button").title = rec ? t("diag.availableAfter") : "";
  $("archive-warning").hidden = !state.archive_error;
  $("archive-warning").textContent = state.archive_error || "";
  route();
  $("live").hidden = $("live-diagnostics").hidden = $("stop-button").hidden = !rec;
  $("prepare").hidden = !!rec;
  if ($("stop-dialog").open && rec?.id !== stopId) $("stop-dialog").close();
  if (rec) renderRecording(rec);
  else {
    $("screen-content").replaceChildren();
    previewSession = null;
    prepare();
  }
  if (state.job && state.job.at !== lastJob) {
    const j = state.job;
    const jobMessage = () => (state.job?.at === j.at ? state.job.message : j.message);
    if (j.phase === "failed" || j.kind === "recover") notice(jobMessage, "error");
    else if (j.kind === "stop" && j.phase === "done") {
      notice(() => t("stop.saved", { id: j.session }));
      if (confirmedStop === j.session) {
        confirmedStop = null;
        location.hash = "archiv";
      }
      loadSessions();
    } else if (j.kind === "check" && j.phase === "done") {
      notice(jobMessage);
      loadSystem(true);
    }
    lastJob = j.at;
  }
  refreshBanner();
  $("machine").textContent = [
    state.machine.host,
    state.displays === 1
      ? t("screens.single")
      : state.displays
        ? t("screens.count", { count: number(state.displays) })
        : null,
  ]
    .filter(Boolean)
    .join(" · ");
  $("connection").replaceChildren(
    el("i", { class: "dot" }),
    el("span", {}, demo ? t("connection.demo") : t("connection.ok")),
  );
  document.querySelector(".app-foot").classList.remove("off");
}
async function poll() {
  if (busy) return;
  busy = true;
  try {
    const requestedLanguage = language;
    const next = await api("/api/state");
    if (requestedLanguage !== language) return;
    if (state?.recording && !next.recording) {
      resetForm();
      loadSessions();
      const saved = next.latest;
      if (saved?.id === state.recording.id && saved.end_reason !== "stopped") {
        notice(
          () => [endReason(saved.end_reason) || t("end.generic"), saved.id].join(" · "),
          saved.status === "finished" ? "ok" : "error",
        );
      }
    }
    if (offline && !state) notice("");
    state = next;
    offline = false;
    receivedAt = performance.now();
    render();
  } catch (e) {
    offline = true;
    tick();
    $("connection").replaceChildren(el("i", { class: "dot" }), el("span", {}, t("connection.lost")));
    document.querySelector(".app-foot").classList.add("off");
    if (!state) notice(() => t("connection.error", { error: e.message }), "error");
    else updateForm();
  } finally {
    busy = false;
  }
}
async function openReview(source, sid) {
  const key = (reviewKey = location.hash);
  refreshReview = null;
  $("review-title").textContent = t("nav.review");
  $("review-meta").textContent = "";
  $("review-body").textContent = t("review.loading");
  try {
    const s = await api("/api/library/" + source + "/" + encodeURIComponent(sid));
    if (key !== reviewKey) return;
    $("review-title").textContent = s.scenario || s.study || s.id;
    renderReview(s);
  } catch (e) {
    if (key === reviewKey) $("review-body").textContent = e.message;
  }
}
function renderReview(s) {
  const body = $("review-body"),
    media = el("div"),
    info = el("p", { class: "review-info" });
  const player = el("div", { class: "card review-player" }, media, info);
  const stepsPanel = el(
    "div",
    { class: "card review-steps" },
    el(
      "header",
      { class: "card-head" },
      el("h2", { "data-i18n": "review.timeline" }, t("review.timeline")),
      el("span", { class: "muted" }, countLabel("review.steps", s.timeline.length)),
    ),
  );
  body.replaceChildren(el("div", { class: "review-layout" }, player, stepsPanel));
  const video =
    s.video &&
    el("video", {
      class: "review-video",
      src: s.video,
      controls: true,
      preload: "metadata",
      "data-i18n-aria-label": "review.video",
      "aria-label": t("review.video"),
    });
  const shot = el("img", {
    class: "shot",
    "data-i18n-alt": "review.shot",
    alt: t("review.shot"),
    hidden: true,
  });
  if (video) {
    media.append(video);
    video.onerror = () => {
      video.hidden = true;
      info.dataset.i18n = "review.videoError";
      info.textContent = t("review.videoError");
    };
  }
  media.append(shot);
  shot.onerror = () => {
    shot.hidden = true;
    info.dataset.i18n = "review.shotError";
    info.textContent = t("review.shotError");
  };
  refreshReview = () => {
    $("review-meta").textContent = [s.id, date(s.started_at), clock(s.duration_ms)]
      .filter(Boolean)
      .join(" · ");
    stepsPanel.querySelector(".muted").textContent = countLabel("review.steps", s.timeline.length);
    if (info.dataset.i18n || info.dataset.error) return;
    info.textContent = [
      s.excerpt ? t("review.excerpt") : null,
      countLabel("diag.events", s.counts?.events),
      countLabel("diag.shots", s.counts?.screenshots),
      s.sync_offset_ms != null ? "Sync " + s.sync_offset_ms + " ms" : "",
      s.delete_after
        ? t("review.retention", { date: date(s.delete_after, { dateStyle: "medium", timeZone: "UTC" }) })
        : "",
      s.expired ? t("review.expired") : "",
      s.error || endReason(s.end_reason),
    ]
      .filter(Boolean)
      .join(" · ");
  };
  refreshReview();
  const timeline = el("div", { class: "timeline" });
  const choose = (step, button) => {
    timeline.querySelector(".selected")?.classList.remove("selected");
    button.classList.add("selected");
    if (video && !video.hidden) {
      video.currentTime = Math.max(0, step.video_t ?? (step.t + (s.sync_offset_ms || 0)) / 1000);
    } else if (step.image) {
      shot.hidden = false;
      shot.src = step.image;
    } else {
      shot.hidden = true;
    }
  };
  for (const step of s.timeline) {
    const button = el(
      "button",
      { class: "step" },
      el("time", {}, clock(step.t)),
      el(
        "b",
        { "data-i18n": eventKeys[step.type] || (!step.type && "review.step") },
        eventName(step.type) || t("review.step"),
      ),
      el("span", {}, step.text || ""),
    );
    button.onclick = () => choose(step, button);
    timeline.append(button);
  }
  stepsPanel.append(
    s.timeline.length
      ? timeline
      : el("p", { class: "empty", "data-i18n": "review.noSteps" }, t("review.noSteps")),
  );
  if (!video) {
    const first = s.timeline.findIndex((step) => step.image);
    if (first >= 0) choose(s.timeline[first], timeline.children[first]);
  }
  if (s.source === "local") {
    const actions = el("div", { class: "review-actions" });
    const process = el(
      "button",
      {
        class: "btn",
        "data-i18n": s.status === "processed" ? "review.reprocess" : "review.process",
        disabled: !!state?.recording || s.status === "processing",
      },
      s.status === "processed" ? t("review.reprocess") : t("review.process"),
    );
    process.onclick = async () => {
      process.disabled = true;
      try {
        await api("/api/sessions/" + encodeURIComponent(s.id) + "/process", {});
        info.dataset.i18n = "review.processing";
        info.textContent = t("review.processing");
        await loadSessions();
      } catch (e) {
        delete info.dataset.i18n;
        info.dataset.error = "true";
        info.textContent = e.message;
        process.disabled = false;
      }
    };
    actions.append(process);
    if (!demo)
      actions.append(
        el(
          "button",
          {
            class: "btn",
            onclick: () =>
              api("/api/sessions/" + encodeURIComponent(s.id) + "/reveal", {}).catch((e) => {
                delete info.dataset.i18n;
                info.dataset.error = "true";
                info.textContent = e.message;
              }),
          },
          icon("folder"),
          el("span", { "data-i18n": "review.folder" }, t("review.folder")),
        ),
      );
    player.append(actions);
  }
}
function renderEnvironment() {
  if (!demo) {
    $("environment").textContent = t("nav.interviewer");
    return;
  }
  $("demo-menu")?.remove();
  const menu = el(
    "div",
    { id: "demo-menu", popover: "auto", class: "demo-menu" },
    el("h3", {}, t("demo.controls")),
  );
  for (const [key, label, options] of [
    [
      "mic",
      t("live.mic"),
      [
        ["normal", t("live.signal")],
        ["quiet", t("live.silence")],
        ["lost", t("live.noLevel")],
      ],
    ],
    [
      "recorder",
      t("archive.recording"),
      [
        ["normal", t("live.running")],
        ["stalled", t("demo.stalled")],
      ],
    ],
  ]) {
    const select = el(
      "select",
      {
        onchange: (e) => {
          demo.adjust(key, e.target.value);
          poll();
        },
      },
      options.map(([v, n]) => el("option", { value: v }, n)),
    );
    select.value = demo.settings()[key];
    menu.append(el("label", {}, label, select));
  }
  menu.append(
    el(
      "button",
      {
        class: "btn",
        onclick: () => {
          demo.adjust("reset");
          location.reload();
        },
      },
      t("demo.reset"),
    ),
  );
  document.body.append(menu);
  $("environment").replaceChildren(
    el(
      "button",
      { class: "demo-trigger", popovertarget: "demo-menu", title: t("demo.controls") },
      icon("flask"),
      t("demo.mode"),
    ),
  );
}
function showLanguage() {
  translatePage();
  refreshBanner();
  $("language").value = language;
  collapse(sidebar.classList.contains("collapsed"));
  fullscreenLabel();
  renderEnvironment();
  if (state) {
    render();
    if (offline) {
      $("connection").textContent = t("connection.lost");
      document.querySelector(".app-foot").classList.add("off");
      tick();
    }
  } else {
    $("study-name").textContent = $("crumb-study").textContent = t("nav.lab");
    route();
  }
  renderLists();
  refreshReview?.();
  if ($("stop-dialog").open && state?.recording)
    $("stop-copy").textContent = t("stop.copy", { id: state.recording.pseudonym });
}
$("language").onchange = (event) => {
  selectLanguage(event.target.value);
  systemLoaded = false;
  showLanguage();
  poll();
};
showLanguage();
poll();
loadSessions();
setInterval(poll, 1000);
setInterval(loadSessions, 5000);
