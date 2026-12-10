// All demo actions stay in this tab, including stopping and starting a session.
const key = "labrec.demo.v2";
const initialTime = Date.now();
const study = "Reisebuchung";
const actions = ["Zugverbindung finden", "Fahrtdetails prüfen", "Reise merken"];
const archived = actions.map((scenario, i) => {
  const started = new Date();
  started.setDate(started.getDate() - (i < 2 ? 1 : 2));
  started.setHours(15 - 2 * i, [32, 14, 48][i], 0, 0);
  return {
    id: "demo-P0" + (7 - i),
    pseudonym: "P0" + (7 - i),
    study,
    scenario,
    started_at: started.toISOString(),
    status: i === 1 ? "finished" : "processed",
    duration_ms: [1098000, 1422000, 957000][i],
    counts: { events: 86 + i * 19, screenshots: 28 + i },
    source: "local",
    cover: "/demo-cover-" + i + ".webp",
    sync_offset_ms: 14,
    delete_after: null,
    expired: false,
  };
});
function fresh() {
  return {
    recordings: structuredClone(archived),
    current: {
      id: "demo-P08",
      pseudonym: "P08",
      study,
      scenario: actions[0],
      started: Date.now() - 504000,
    },
    mic: "normal",
    recorder: "normal",
    job: null,
  };
}
let data;
try {
  data = JSON.parse(sessionStorage.getItem(key)) || fresh();
} catch {
  data = fresh();
}
function save() {
  sessionStorage.setItem(key, JSON.stringify(data));
}
save();
export function settings() {
  return { mic: data.mic, recorder: data.recorder };
}
export function adjust(name, value) {
  if (name === "reset") data = fresh();
  else data[name] = value;
  if (name === "recorder" && value === "stalled") data.stalledAt = Date.now();
  save();
}
const timeline = [
  { t: 0, video_t: 0, type: "navigate", text: "Verbindungssuche" },
  { t: 5000, video_t: 5, type: "click", text: "Fahrtdetails anzeigen" },
  { t: 10000, video_t: 10, type: "click", text: "Reise merken" },
];
function live() {
  if (!data.current) return null;
  const now = Date.now(),
    c = data.current;
  const elapsed = now - c.started;
  const quiet = data.mic === "quiet",
    stalled = data.recorder === "stalled";
  const sample = Math.floor((now - initialTime) / 180);
  const levels = Array.from({ length: 40 }, (_, i) => {
    const n = sample + i;
    return quiet
      ? -90
      : -46 + 30 * Math.abs(Math.sin(n * 0.27) * Math.cos(n * 0.83)) + 7 * Math.sin(n * 0.78);
  });
  return {
    ...c,
    status: "recording",
    elapsed_ms: elapsed,
    started_at: new Date(c.started).toISOString(),
    start_host: "fernweg.example",
    recorder_alive: true,
    demo_screen: true,
    preview: { at: (now - (stalled ? 9000 : 0)) / 1000 },
    capture: {
      enabled: true,
      alive: true,
      audio: true,
      mic: "Scarlett Solo · USB Audio",
      audio_at: (now - (data.mic === "lost" ? 9000 : 0)) / 1000,
      audio_levels: levels,
      fps_measured: stalled ? 0 : 30,
      bytes: Math.max(0, Math.round(((stalled ? data.stalledAt || now : now) - c.started) * 580)),
      bytes_per_s: stalled ? 0 : 580000,
    },
    browser: {
      events: 126,
      screenshots: 37,
      network: 96,
      events_30s: 3,
      activity: [
        { t: 478000, type: "navigate", text: "Fahrplan öffnen" },
        { t: 490000, type: "select", text: "Zürich HB → Interlaken Ost" },
        { t: 501000, type: "click", text: "Verbindung 09:02 – 10:58" },
      ].filter((e) => e.t <= elapsed),
    },
    sync: { shown: true },
    disk_free: 182 * 1024 ** 3,
    log: ["Chrome verbunden", "Bildschirm und Mikrofon werden aufgezeichnet"],
    issues: stalled ? [{ level: "error", text: "Die Aufnahmedatei wächst seit 9 Sekunden nicht mehr." }] : [],
  };
}
export async function request(path, body) {
  if (path === "/api/state")
    return {
      machine: { host: "Studio 01" },
      displays: 2,
      recording: live(),
      job: data.job,
      processing: [],
      prepare: {
        study,
        scenario: actions[0],
        retention_days: 90,
        pseudonym:
          "P" +
          String(
            1 + Math.max(0, ...data.recordings.map((s) => Number(/^P(\d+)$/.exec(s.pseudonym)?.[1]) || 0)),
          ).padStart(2, "0"),
        start_url: "https://fernweg.example",
        consent_types: ["screen", "audio", "keystrokes", "network"],
      },
    };
  if (path === "/api/sessions") return data.recordings;
  if (path.startsWith("/api/library/")) {
    const s = data.recordings.find((r) => r.id === path.split("/").pop());
    if (!s) throw Error("Demo-Aufnahme nicht gefunden");
    return { ...s, video: "/demo-reise.mp4", timeline, excerpt: true };
  }
  if (path === "/api/stop") {
    const c = data.current;
    if (!c || body.session !== c.id) throw Error("Die aktive Sitzung hat gewechselt.");
    data.recordings.unshift({
      ...c,
      source: "local",
      started_at: new Date(c.started).toISOString(),
      duration_ms: Date.now() - c.started,
      counts: { events: 126, screenshots: 37 },
      status: "finished",
    });
    data.current = null;
    data.job = { kind: "stop", phase: "done", at: Date.now(), session: c.id };
  } else if (path === "/api/start") {
    data.current = {
      id: "demo-" + Date.now(),
      pseudonym: body.pseudonym,
      started: Date.now(),
      study,
      scenario: actions[0],
    };
    data.job = { kind: "start", phase: "done", at: Date.now(), session: data.current.id };
  } else if (path.startsWith("/api/system")) {
    return ["Mikrofon", "Bildschirm", "Speicher"].map((title) => ({ title, value: "Bereit", status: "ok" }));
  } else if (path === "/api/check") {
    data.job = { kind: "check", phase: "done", at: Date.now(), message: "Synchronisation geprüft · 14 ms" };
  } else if (path.endsWith("/process")) {
    const item = data.recordings.find((s) => s.id === path.split("/")[3]);
    if (item) item.status = "processed";
  } else throw Error("Unbekannte Demo-Aktion");
  save();
  return {};
}
