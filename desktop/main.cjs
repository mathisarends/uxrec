const { app, BrowserWindow, dialog, screen } = require("electron");
const { spawn } = require("node:child_process");
const { existsSync } = require("node:fs");
const path = require("node:path");
const readline = require("node:readline");

let server;
let quitting = false;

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
      env: { ...process.env, PYTHONUNBUFFERED: "1" },
      stdio: ["pipe", "pipe", "pipe"],
    },
  );
  let diagnostics = "";
  server.stderr.on("data", (chunk) => {
    diagnostics = (diagnostics + chunk).slice(-2000);
  });
  server.on("error", (err) => {
    dialog.showErrorBox(
      "Labrec",
      "Der Recorder konnte nicht starten. Bitte zuerst uv sync ausführen.\n" + err.message,
    );
    app.quit();
  });
  server.on("exit", () => {
    if (!quitting) {
      dialog.showErrorBox("Labrec", "Der Konsolenserver wurde beendet.\n" + diagnostics);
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
