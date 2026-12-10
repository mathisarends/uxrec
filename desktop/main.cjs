const { app, BrowserWindow, dialog, screen, session } = require("electron");
const { spawn } = require("node:child_process");
const { existsSync } = require("node:fs");
const path = require("node:path");
const readline = require("node:readline");

let server;
let quitting = false;

async function showStudioError(key, detail) {
  const cookies = await session.defaultSession.cookies.get({
    url: "http://127.0.0.1/",
    name: "labrec_language",
  });
  const languages = [cookies[0]?.value, ...app.getPreferredSystemLanguages()];
  const language =
    languages.map((tag) => tag?.toLowerCase().split("-")[0]).find((tag) => tag === "de" || tag === "en") ||
    "de";
  const messages = require(`../src/uxrec/ui/static/locales/${language}.json`);
  dialog.showErrorBox("Labrec", messages[key] + "\n" + detail);
}

app.whenReady().then(() => {
  const root = path.join(__dirname, "..");
  const python = path.join(root, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
  const local = existsSync(python);
  server = spawn(
    local ? python : "uxrec",
    [...(local ? ["-u", "-m", "uxrec"] : []), "ui", "--no-window", "--parent-stdin", "--port", "0"],
    {
      cwd: root,
      windowsHide: true,
      env: { ...process.env, PYTHONUNBUFFERED: "1", UXREC_STUDIO_PID: String(process.pid) },
      stdio: ["pipe", "pipe", "pipe"],
    },
  );
  let diagnostics = "";
  server.stderr.on("data", (chunk) => {
    diagnostics = (diagnostics + chunk).slice(-2000);
  });
  server.on("error", async (err) => {
    await showStudioError("desktop.startError", err.message);
    app.quit();
  });
  server.on("exit", async () => {
    if (!quitting) {
      await showStudioError("desktop.exit", diagnostics);
      app.quit();
    }
  });
  const lines = readline.createInterface({ input: server.stdout });
  lines.on("line", (line) => {
    const match = /^uxrec console on (http:\/\/127\.0\.0\.1:\d+\/)\s*$/.exec(line);
    if (!match) return;
    const target =
      screen.getAllDisplays().find((d) => d.id !== screen.getPrimaryDisplay().id) ||
      screen.getPrimaryDisplay();
    const win = new BrowserWindow({
      ...target.workArea,
      autoHideMenuBar: true,
      backgroundColor: "#000000",
      webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false },
    });
    win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
    win.webContents.on("will-navigate", (event, url) => {
      if (new URL(url).origin !== new URL(match[1]).origin) event.preventDefault();
    });
    win.loadURL(match[1] + (process.argv.includes("--demo") ? "demo" : ""));
  });
});
app.on("window-all-closed", () => app.quit());
app.on("before-quit", () => {
  quitting = true;
  server?.stdin.end();
});
