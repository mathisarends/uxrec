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
  reviewKey;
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
function notice(text, tone = "ok") {
  $("banner").hidden = !text;
  $("banner").className = "notice " + tone;
  $("banner").textContent = text;
}
async function api(path, body) {
  if (demo) return demo.request(path, body);
  const options = { headers: { "X-Uxrec-Token": token }, signal: AbortSignal.timeout(12000) };
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw Error(data.error || response.statusText);
  return data;
}
const number = (n) => Number(n).toLocaleString("de-DE");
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
    (n / 1024 ** (gb ? 3 : 2)).toLocaleString("de-DE", { maximumFractionDigits: gb ? 1 : 0 }) +
    (gb ? " GB" : " MB")
  );
}
function date(iso) {
  if (!iso) return "–";
  const d = new Date(iso);
  return Number.isNaN(+d)
    ? "–"
    : d.toLocaleString("de-DE", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}
const names = {
  processed: "Verarbeitet",
  finished: "Gespeichert",
  partial: "Teilaufnahme",
  failed: "Fehlgeschlagen",
  crashed: "Abgebrochen",
  processing: "Verarbeitet …",
  recording: "In Aufnahme",
  starting: "Startet",
};
const eventNames = {
  click: "Klick",
  navigate: "Navigation",
  navigation: "Navigation",
  select: "Auswahl",
  scroll: "Scrollen",
  key: "Taste",
  input: "Eingabe",
  type: "Eingabe",
  submit: "Absenden",
  done: "Ende",
};
const endReasons = {
  capture_exited: "Bildschirmaufnahme beendet",
  recorder_crashed: "Recorder ausgefallen",
  chrome_exited: "Teilnehmerbrowser geschlossen",
  interrupted: "Aufnahme unterbrochen",
};
const consentNames = {
  screen: "Bildschirm",
  audio: "Mikrofon",
  keystrokes: "Tastatureingaben",
  network: "Netzwerk",
  webcam: "Webcam",
};
const pageTitles = { studio: "Live-Ansicht", archiv: "Aufnahmen", diagnose: "Diagnose" };
const sidebar = $("shell");
function collapse(value) {
  sidebar.classList.toggle("collapsed", value);
  $("toggle-nav").setAttribute("aria-expanded", String(!value));
  $("toggle-nav").setAttribute("aria-label", value ? "Seitenleiste ausklappen" : "Seitenleiste einklappen");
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
  $("crumb").textContent = detail ? "Aufnahmen / Durchsicht" : pageTitles[page];
  document.title = "Labrec · " + (detail ? "Durchsicht" : pageTitles[page]);
  for (const a of document.querySelectorAll(".nav")) {
    const active = a.dataset.view === page;
    a.classList.toggle("active", active);
    if (active) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  if (detail && state && reviewKey !== location.hash) openReview(source, sid);
  else if (!detail && reviewKey) {
    reviewKey = null;
    $("review-body").replaceChildren();
  }
  if (page === "diagnose" && state && !systemLoaded) loadSystem();
}
window.addEventListener("hashchange", route);
$("search").addEventListener("input", renderLists);

function sessionList(items, empty) {
  if (!items.length) return el("div", { class: "card empty" }, empty);
  const labels = ["Aufnahme", "Zeitpunkt", "Dauer", "Status", ""];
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
          "aria-label": "Aufnahme ansehen · " + title + " · " + (s.pseudonym || s.id),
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
              [s.pseudonym, s.study, s.source === "archive" && "Archiv"].filter(Boolean).join(" · "),
            ),
          ),
        ),
        el("span", { class: "date" }, date(s.started_at)),
        el("span", { class: "duration" }, clock(s.duration_ms)),
        badge(names[status] || status, tone, status === "processed" ? "check" : ""),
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
  $("library-total").textContent = items.length + (items.length === 1 ? " Sitzung" : " Sitzungen");
  const q = $("search").value.trim().toLocaleLowerCase("de");
  const filtered = items.filter((s) =>
    [s.id, s.study, s.scenario, s.pseudonym, names[s.status]].join(" ").toLocaleLowerCase("de").includes(q),
  );
  $("archive-list").replaceChildren(
    sessionList(filtered, q ? "Keine passenden Aufnahmen gefunden." : "Noch keine Aufnahmen vorhanden."),
  );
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
    $("archive-list").replaceChildren(el("p", { class: "empty" }, "Archiv nicht erreichbar · " + e.message));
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
  setBadge(
    "screen-status",
    !hasFrame ? "Kein Bild" : current ? "Live" : "Standbild",
    current ? "ok" : "neutral",
  );
  $("screen-detail").textContent = current
    ? "Live-Vorschau · 1 Bild/s"
    : hasFrame
      ? "Letztes empfangenes Bild"
      : "Vorschau ausstehend";
  if (previewSession !== rec.id) {
    box.replaceChildren();
    previewAt = null;
    previewSession = rec.id;
  }
  if (!hasFrame) {
    box.textContent = rec.capture.enabled ? "Warte auf das erste Bild …" : "Bildschirmaufnahme deaktiviert";
  } else if (rec.demo_screen) {
    if (!box.querySelector("iframe"))
      box.replaceChildren(
        el("iframe", { src: "/participant.html", title: "Simulierter Teilnehmerbildschirm", tabindex: "-1" }),
      );
    for (const animation of box.querySelector("iframe").contentDocument?.getAnimations() || []) {
      if (current && animation.playState === "paused") animation.play();
      if (!current && animation.playState !== "paused") animation.pause();
    }
  } else if (frame.at !== previewAt) {
    let img = box.querySelector("img");
    if (!img) {
      img = el("img", { alt: "Bildschirm der teilnehmenden Person" });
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
    !c.audio ? "Aus" : !measured ? "Kein Messwert" : silent ? "Stille" : "Signal aktiv",
    !c.audio ? "neutral" : !measured || silent ? "warn" : "ok",
  );
  $("mic-name").textContent = c.mic || (c.audio ? "Standardmikrofon" : "Audio deaktiviert");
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
    ? "Offline"
    : stopping
      ? "Speichert …"
      : starting
        ? "Startet …"
        : broken
          ? "Prüfen"
          : !c.enabled
            ? "Nur Ereignisse"
            : c.alive !== true || c.bytes_per_s == null
              ? "Wird geprüft"
              : "Läuft";
  const tone = broken ? "error" : status === "Läuft" ? "ok" : "neutral";
  setBadge("capture-state", status, tone);
  setBadge("session-badge", status === "Läuft" ? "In Aufnahme" : status, status === "Läuft" ? "hot" : tone);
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
  $("studio-title").textContent = rec.scenario || "Sitzung " + (rec.pseudonym || rec.id);
  const started =
    rec.started_at &&
    new Date(rec.started_at).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
  $("session-meta").textContent = [
    rec.pseudonym && "Teilnehmer " + rec.pseudonym,
    started && "Beginn " + started + " Uhr",
    rec.start_host,
  ]
    .filter(Boolean)
    .join("  ·  ");
  const issues = rec.issues.map((i) => el("div", { class: "issue " + i.level }, i.text));
  if (state.displays === 1)
    issues.push(
      el(
        "p",
        { class: "issue" },
        "Ein Bildschirm angeschlossen. Die Interviewer-Ansicht ist im Aufnahmebild sichtbar.",
      ),
    );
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
            el("div", {}, el("strong", {}, eventNames[e.type] || e.type), el("small", {}, e.text || "")),
          ),
        )
      : [el("li", { class: "muted" }, "Noch keine Ereignisse.")]),
  );
  if (!$("diagnostics").hidden) {
    $("log").replaceChildren(...rec.log.map((s) => el("li", {}, s)));
    $("diag-stats").textContent = [
      number(rec.browser.events) + " Ereignisse",
      (rec.browser.screenshots ?? "–") + " Screenshots",
      size(rec.disk_free) + " frei",
      "Sync-Marker " + (rec.sync.shown ? "erfasst" : "ausstehend"),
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
document.addEventListener("fullscreenchange", () => {
  const label = document.fullscreenElement ? "Vollbild schließen" : "Vollbild";
  $("expand").setAttribute("aria-label", label);
  $("expand").title = label;
});

function resetForm() {
  form.reset();
  delete form.pseudonym.dataset.edited;
  delete form.start_url.dataset.edited;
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
        ? "Aufbewahrungsdauer in uxrec.toml festlegen."
        : missing
          ? "Pseudonym, Referenz und Einwilligungen erforderlich."
          : "Bereit zur Aufnahme");
}
form.oninput = (e) => {
  if (e.target.name) e.target.dataset.edited = "1";
  updateForm();
};
function prepare() {
  $("studio-title").textContent = "Sitzung vorbereiten";
  setBadge("session-badge", "Bereit", "neutral");
  const p = state.prepare;
  $("session-meta").textContent = p?.study || "Neue Sitzung";
  $("issues").replaceChildren(
    ...(state.displays === 1
      ? [
          el(
            "p",
            { class: "issue" },
            "Ein Bildschirm angeschlossen. Die Interviewer-Ansicht wird mit aufgezeichnet.",
          ),
        ]
      : []),
  );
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
            " " + (consentNames[type] || type),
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
    const checks = await api("/api/system" + (refresh ? "?refresh=1" : ""));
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
  $("stop-copy").textContent =
    "Die Sitzung von " +
    state.recording.pseudonym +
    " wird gespeichert und steht anschließend unter Aufnahmen bereit.";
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
  const study = rec?.study || state.prepare?.study || "Labor";
  $("study-name").textContent = $("crumb-study").textContent = study;
  $("study-initial").textContent = study.charAt(0).toUpperCase();
  $("check-button").disabled = !!rec || state.job?.phase === "running";
  $("check-button").title = rec ? "Nach der laufenden Aufnahme verfügbar" : "";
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
    if (j.phase === "failed" || j.kind === "recover") notice(j.message, "error");
    else if (j.kind === "stop" && j.phase === "done") {
      notice("Aufnahme gespeichert · " + j.session);
      if (confirmedStop === j.session) {
        confirmedStop = null;
        location.hash = "archiv";
      }
      loadSessions();
    } else if (j.kind === "check" && j.phase === "done") {
      notice(j.message);
      loadSystem(true);
    }
    lastJob = j.at;
  }
  $("machine").textContent = [
    state.machine.host,
    state.displays === 1
      ? "Ein Bildschirm · Konsole im Bild"
      : state.displays
        ? state.displays + " Bildschirme"
        : null,
  ]
    .filter(Boolean)
    .join(" · ");
  $("connection").replaceChildren(
    el("i", { class: "dot" }),
    el("span", {}, demo ? "Demo verbunden" : "Konsole verbunden"),
  );
  document.querySelector(".app-foot").classList.remove("off");
}
async function poll() {
  if (busy) return;
  busy = true;
  try {
    const next = await api("/api/state");
    if (state?.recording && !next.recording) {
      resetForm();
      loadSessions();
      const saved = next.latest;
      if (saved?.id === state.recording.id && saved.end_reason !== "stopped") {
        notice(
          [endReasons[saved.end_reason] || "Sitzung beendet", saved.id].join(" · "),
          saved.status === "finished" ? "ok" : "error",
        );
      }
    }
    if (offline && !state && $("banner").textContent.startsWith("Konsole nicht erreichbar")) notice("");
    state = next;
    offline = false;
    receivedAt = performance.now();
    render();
  } catch (e) {
    offline = true;
    tick();
    $("connection").replaceChildren(el("i", { class: "dot" }), el("span", {}, "Verbindung unterbrochen"));
    document.querySelector(".app-foot").classList.add("off");
    if (!state) notice("Konsole nicht erreichbar · " + e.message, "error");
    else updateForm();
  } finally {
    busy = false;
  }
}
async function openReview(source, sid) {
  const key = (reviewKey = location.hash);
  $("review-title").textContent = "Durchsicht";
  $("review-meta").textContent = "";
  $("review-body").textContent = "Aufnahme wird geladen …";
  try {
    const s = await api("/api/library/" + source + "/" + encodeURIComponent(sid));
    if (key !== reviewKey) return;
    $("review-title").textContent = s.scenario || s.study || s.id;
    $("review-meta").textContent = [s.id, date(s.started_at), clock(s.duration_ms)]
      .filter(Boolean)
      .join(" · ");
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
      el("h2", {}, "Ablauf"),
      el("span", { class: "muted" }, s.timeline.length + " Schritte"),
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
      "aria-label": "Zeitlicher Ablauf der Aufnahme",
    });
  const shot = el("img", { class: "shot", alt: "Screenshot des ausgewählten Schritts", hidden: true });
  if (video) {
    media.append(video);
    video.onerror = () => {
      video.hidden = true;
      info.textContent =
        "Video kann hier nicht abgespielt werden. Vorhandene Screenshots lassen sich über die Schritte öffnen.";
    };
  }
  media.append(shot);
  shot.onerror = () => {
    shot.hidden = true;
    info.textContent = "Screenshot nicht verfügbar.";
  };
  info.textContent = [
    s.excerpt ? "Demo-Ausschnitt · 15 Sekunden" : null,
    (s.counts?.events ?? "–") + " Ereignisse",
    (s.counts?.screenshots ?? "–") + " Screenshots",
    s.sync_offset_ms != null ? "Sync " + s.sync_offset_ms + " ms" : "",
    s.delete_after ? "Aufbewahrung bis " + s.delete_after : "",
    s.expired ? "Aufbewahrung abgelaufen" : "",
    s.error || endReasons[s.end_reason],
  ]
    .filter(Boolean)
    .join(" · ");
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
      el("b", {}, eventNames[step.type] || step.type || "Schritt"),
      el("span", {}, step.text || ""),
    );
    button.onclick = () => choose(step, button);
    timeline.append(button);
  }
  stepsPanel.append(
    s.timeline.length ? timeline : el("p", { class: "empty" }, "Keine Schritte aufgezeichnet."),
  );
  if (!video) {
    const first = s.timeline.findIndex((step) => step.image);
    if (first >= 0) choose(s.timeline[first], timeline.children[first]);
  }
  if (s.source === "local") {
    const actions = el("div", { class: "review-actions" });
    const process = el(
      "button",
      { class: "btn", disabled: !!state?.recording || s.status === "processing" },
      s.status === "processed" ? "Erneut verarbeiten" : "Verarbeiten",
    );
    process.onclick = async () => {
      process.disabled = true;
      try {
        await api("/api/sessions/" + encodeURIComponent(s.id) + "/process", {});
        info.textContent = "Verarbeitung angestoßen.";
        await loadSessions();
      } catch (e) {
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
                info.textContent = e.message;
              }),
          },
          icon("folder"),
          "Ordner öffnen",
        ),
      );
    player.append(actions);
  }
}
if (demo) {
  const menu = el(
    "div",
    { id: "demo-menu", popover: "auto", class: "demo-menu" },
    el("h3", {}, "Demo steuern"),
  );
  for (const [key, label, options] of [
    [
      "mic",
      "Mikrofon",
      [
        ["normal", "Signal aktiv"],
        ["quiet", "Stille"],
        ["lost", "Kein Messwert"],
      ],
    ],
    [
      "recorder",
      "Aufnahme",
      [
        ["normal", "Läuft"],
        ["stalled", "Datei wächst nicht"],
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
          location.href = "/demo";
        },
      },
      "Demo zurücksetzen",
    ),
  );
  document.body.append(menu);
  $("environment").append(
    el(
      "button",
      { class: "demo-trigger", popovertarget: "demo-menu", title: "Demo steuern" },
      icon("flask"),
      "Demo-Modus",
    ),
  );
} else $("environment").textContent = "Interviewer";
route();
poll();
loadSessions();
setInterval(poll, 1000);
setInterval(loadSessions, 5000);
