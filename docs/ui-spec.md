# uxrec console — Spec

Dec 9, 2026 · Draft

## Overview

The uxrec console is a small browser UI for the moderator. It covers what the CLI does today (prepare, start, stop, process, list and delete sessions) and adds two things the CLI cannot do well: task markers and timestamped notes during a session.

It works like a presenter view: the participant's display shows only the session's Chrome and is recorded; the moderator's second display shows the console and is not.

It is a thin layer over the recorder. The session folder stays the only source of truth, so CLI and console are interchangeable: a session started in one can be stopped, listed or processed in the other.

This spec builds on [spec.md](spec.md). Nothing in the session format changes except the new `moderator.jsonl`.

## Goals and non-goals

Goals:

- A moderator who never uses a terminal runs a whole session from one page.
- Recording cannot start before consent is recorded for every captured data type.
- A failing stream (capture exited, no events, disk full) is visible within seconds, not after the session.
- Task boundaries and moderator notes land on the session time axis.

Non-goals:

- Anything the participant sees. The participant's display shows only the session's Chrome.
- Annotation and in-depth analysis are handled by scrubline.
- Accounts, multiple users, access from outside the lab network.

## Presenter layout

The lab machine has two displays, as in a slide tool's presenter mode:

| Display | Shows | Recorded |
| --- | --- | --- |
| Participant's selected display | The session's Chrome | Yes |
| Moderator's selected display | The console | No |

- On a Windows extended desktop, the setup lists the connected displays by number and resolution. Either display can take either role. Changing the participant display also changes the moderator display when the two would coincide.
- Electron and the dedicated `uxrec ui` window move to the selected moderator display before the recorder launches. With `--no-window`, the moderator moves their regular browser window there manually.
- The recorder positions the participant's Chrome before capturing the full physical rectangle of the selected display. The live preview names that display. Disconnecting a selected monitor or moving the capture rectangle ends the session.
- A single display is supported with a warning that the console may appear in the video.

### Shared mouse and keyboard

Both displays belong to one machine: one pointer, one keyboard focus. A moderator who clicks into the console moves the participant's pointer and takes keyboard focus from the participant's window. Typing there while the participant types loses the participant's input. The console is built around that:

- During a session, the console is for reading. Timer, current task and health are readable from a distance without any input.
- The few actions during a session (start or end a task, stop) are one click each. After each one the console hands focus back to the session's Chrome.
- Task markers also work through global hotkeys, which do not take focus.
- Notes need typing. They are written on a second device: the same console page opened on the moderator's laptop, tablet or phone (`uxrec ui --lan`, like a slide tool's remote presenter mode). Both views show the same live state.

## Screens

The interviewer can switch between German and English in the top bar during
setup, recording and review. Study names, participant activity and media retain
their original language.

### 1. Prepare

- **Checklist.** ffmpeg and Chrome found, microphone selected (from `uxrec devices`), free disk space, result of the last sync check with its offset in ms. A button runs `uxrec check`; it briefly opens Chrome on the lab display.
- **Session form.** Study, scenario, tasks and start URL come from `uxrec.toml`. The pseudonym is suggested as the next free number in the study (P08 after P07); numbers of deleted sessions are not reused. Retention days are prefilled from the study.
- **Consent.** One checkbox per captured data type, taken from the configuration (`Config.consent_data_types`: screen, audio, webcam, keystrokes, network), plus the reference of the signed form. Start stays disabled until every box is checked and the reference is set.
- **Start.** Spawns the recorder exactly like `uxrec start` and shows progress until Chrome is open and the sync marker has run.

### 2. Recording

The interviewer has a one-frame-per-second preview of the captured display and
a peak meter from the recorded microphone. Stale telemetry, a quiet input and
a capture that stops advancing are distinguishable.

Laid out like a presenter view: large elements, readable at a glance from beside the participant.

- **Header.** Elapsed time in large type, current task and the next one, session id and pseudonym in small type.
- **Health.** Recorder alive, capture alive, recording file growing, events in the last 30 s, screenshot count, free disk. Each indicator turns red with a one-line reason. "No events for 30 s" is a hint, not an error.
- **Tasks.** The study's tasks as a list. "Start" on a task writes a `task_start` marker; starting the next task ends the current one. "End task" ends it without starting another.
- **Notes.** A text field with quick tags (e.g. `stuck`, `error`, `quote`), shown only when the console is open on a second device. A note is stamped with the moment the moderator started typing, not the moment they pressed Enter.
- **Stop.** Asks for confirmation, stops like `uxrec stop`, then offers "Process now".
- **Unexpected end.** If Chrome or the capture process exits, the page shows the reason from the recorder and links to the partial session.

### 3. Sessions

- **List.** Session id, pseudonym, study, date, duration, status (recording, recorded, processed, failed, partial), sync offset, retention left. Expired sessions are highlighted.
- **Detail.** The player opens the session video. Timestamped steps or browser events allow seeking. Screenshots support review when video is unavailable. The library can include a mounted SeaweedFS archive.
- **Actions.** Process or re-process (with language and transcript options), open in scrubline, show folder, delete (confirmed by typing the session id), delete all expired.

## Moderator data

Task markers and notes go to a new file in the session folder:

```
sessions/<session-id>/
  moderator.jsonl     # task markers and notes, one per line
```

```json
{"id": 3, "t": 412880, "type": "task_start", "task": "checkout"}
{"id": 4, "t": 498310, "type": "note", "text": "looks for the voucher field", "tags": ["stuck"]}
{"id": 5, "t": 521004, "type": "task_end", "task": "checkout"}
```

- The recorder writes this file, not the console, because the recorder owns the session clock. The console sends the marker to the running recorder through the same control channel `uxrec stop` uses.
- A tablet's clock is not the lab machine's clock. The console therefore sends a duration, not a time: "this note started 4,200 ms ago". The recorder stamps `t = now - 4200`.
- `events.jsonl` stays browser events only.
- The CLI gets the same commands so both stay interchangeable: `uxrec task start <id>`, `uxrec task end`, `uxrec note "<text>"`.

## Architecture

- `uxrec ui` starts a local HTTP server in the recorder's Python package. It serves a static single-page app and a small JSON API.
- The API calls the same functions as the CLI (spawning the recorder, requesting a stop, check, processing, listing and deleting sessions). The server keeps no state of its own; it reads the sessions directory and the active-session file, so restarting the console loses nothing.
- Live values reach the page through Server-Sent Events or one-second polling.
- By default the server binds to `127.0.0.1`. `--lan` binds to the network for tablet use and requires a token. The terminal prints the URL with the token and a QR code. The console can start recordings and delete sessions, so it must not be open to the whole network.
- The frontend ships prebuilt inside the Python package; installing uxrec needs no Node.
- Processing does not run on the lab machine while a session is recording, because frame extraction and transcription take CPU away from the screen capture.

## Open questions

- Handing focus back after a console click: CDP `Page.bringToFront` on the session tab, or an OS call on the Chrome window? Windows restricts which process may take the foreground.
- Global hotkeys: which keys are safe to take on a machine where the participant works in arbitrary web apps?
- Tasks in the shared step schema: does each step get a `task` field, or does post-processing split `steps.jsonl` per task? The schema is shared with agent runs and scrubline.
- Does the console only read `uxrec.toml`, or also edit studies and tasks?
- Frontend stack: plain HTML and JavaScript, or a small framework built at release time?
