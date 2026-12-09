# uxrec — Spec

Dec 9, 2026 · @Mathis Arends

## Overview

uxrec records on-site usability test sessions into one time-aligned session folder: screen video, think-aloud audio, and every browser interaction. Apart from the consent step, the participant notices nothing: no extension, no banner, no recorder UI.

The output follows the shape of persona-agent runs: coordinate-based steps, a screenshot per step, think-aloud as text. Human sessions can then serve as a gold set, compared with agent runs, scored by the same LLM judge and viewed in scrubline.

This spec fixes behaviour and output. Tools, libraries and internal structure are suggestions unless stated otherwise.

## Goals and non-goals (v1)

v1 covers on-site sessions on a lab machine the moderator controls.

Goals:

- The moderator starts and stops a session with one command each.
- The participant works in a normal-looking Chrome window, with nothing visible from the recorder.
- Each session captures screen video, microphone audio, browser events with coordinates, a screenshot per action and network metadata.
- All streams share one time axis. Target: a click event lands within one video frame of the visible click.
- The result is a self-contained folder that needs no server to open or process.
- A crash of Chrome or the recorder leaves a usable partial recording.

Non-goals:

- Remote sessions (see "Later: remote").
- Live observation or streaming to a second screen.
- Analysis, annotation or replay UI. That is scrubline's job.
- Native desktop or mobile apps; v1 records web applications in Chrome only.

## Architecture

A single recorder process launches Chrome and an OS-level capture process, then writes everything into one session folder.

&#91;embedded content: uxrec architecture · 5 components\]

Post-processing runs after the session and adds the transcript and agent-style steps to the same folder.

- **Recorder.** CLI the moderator runs. It owns the session lifecycle and the session clock, and is the only writer of event data.
- **Chrome.** Launched with `--remote-debugging-port` and a fresh `--user-data-dir` per session, without `--enable-automation`, so no infobar appears. Kiosk or full-screen mode is optional.
- **CDP layer.** cdpify is the natural fit: connect, auto-attach to tabs and iframes, inject the listener, receive bindings, take screenshots, read the `Network` domain.
- **Capture process.** Records screen and microphone into one file. It is stopped gracefully (e.g. `q` on stdin), and MKV or fragmented MP4 keeps a crashed recording readable.
- **Post-processor.** Transcribes audio, applies the sync offset and assembles `steps.jsonl`. It can run on another machine.

## What gets captured

Every stream below is required in v1 unless marked optional. The sources are suggestions.

| Stream | Suggested source | Content |
| --- | --- | --- |
| Screen video | OS-level capture, e.g. ffmpeg | Full display, including native dialogs (file picker, permission prompts) that a page-only capture misses |
| Microphone audio | Same capture process as the video | Think-aloud; one process keeps audio and video on one clock |
| Webcam (optional) | Same capture process | Off by default |
| Browser events | Listener injected via `Page.addScriptToEvaluateOnNewDocument`, reported via `Runtime.addBinding` | Click, double-click, context menu, scroll, key press, input/change, focus, navigation, tab open/close, viewport resize |
| Pointer movement (optional) | Same listener, sampled | Cursor path for hesitation analysis |
| Screenshots | `Page.captureScreenshot` | One per significant action (click, submit, navigation), so human steps match agent steps |
| Network | CDP `Network` domain | URL, method, status, timing; no bodies by default |
| Transcript | Post-processing, speech-to-text | Text with word-level timestamps |

New tabs, popups and cross-origin iframes are covered through `Target.setAutoAttach` with flattened sessions. The listener survives navigations because it is registered for every new document.

## Timing and synchronization

Every record carries `t`, milliseconds since session start. The recorder owns that clock.

- The recorder notes wall-clock and monotonic time at the moment it starts the capture process. That instant is `t = 0`.
- Page events are stamped in the browser with `performance.timeOrigin + performance.now()` and converted to session time by the recorder.
- CDP timestamps (screenshots, network) are converted the same way.
- Capture start-up latency is measured once per session with a sync marker: a short full-screen flash in Chrome before the first task. Its frame in the video gives the offset between recorder clock and video time.
- Acceptance test: a scripted click on a visible target, then a check that the event's `t` and the click's video frame agree within one frame.

## Session output format

One folder per session, readable with standard tools. Exact file names are open; the split is not.

```
sessions/<session-id>/
  session.json        # metadata: pseudonym, scenario/task ids, start time, machine, versions, consent reference
  recording.mkv       # screen + microphone (+ webcam track if enabled)
  events.jsonl        # one browser event per line
  network.jsonl       # one request per line, metadata only
  screenshots/        # one image per significant action, named by event id
  transcript.json     # added by post-processing
  steps.jsonl         # added by post-processing: action + screenshot + speech slice
```

An event line looks roughly like this:

```json
{"id": 412, "t": 83412, "type": "click", "x": 412, "y": 288, "button": "left",
 "tab": "T1", "url": "https://app.example/checkout", "viewport": {"w": 1440, "h": 900},
 "target": {"tag": "BUTTON", "text": "Continue"}, "screenshot": "screenshots/412.png"}
```

- Coordinates are CSS pixels in the viewport, the same space a coordinate-based agent acts in.
- `target` is a hint for analysis only; the agent comparison relies on coordinates and screenshots.
- `steps.jsonl` uses the same schema as agent-run steps, so the LLM judge and scrubline read human and agent runs without adapters.

## Privacy and consent

Recording is unobtrusive, never covert: it starts only after documented consent.

- The consent form names each data type separately: screen, audio, webcam, keystrokes, network. `session.json` references the signed form.
- Password fields and elements marked `data-uxrec-mask` never log values. Key events there record only that a key was pressed.
- Participants appear under a pseudonym. The pseudonym-to-person mapping is stored outside the session folder.
- Each study sets a retention period. A delete command removes a session completely.
- Sessions with a customer's users need a data processing agreement with that customer.
- The moderator tells the participant when recording starts and stops; there is no on-screen indicator.

## Later: remote

Remote sessions need a Chrome extension (Manifest V3), because a participant's own browser cannot be launched with debugging flags. The extension is a second producer of the same session format; nothing downstream changes.

- Events: content script with `all_frames`, same listener and schema as the on-site recorder.
- Video and audio: `tabCapture` plus microphone, recorded in an offscreen document.
- Network: `webRequest` for metadata. Not `chrome.debugger`, which shows a visible "is debugging this browser" bar.
- Upload: the finished session folder goes to a server.

v1 should keep the listener and the event schema independent of how they are injected, so both producers can share them.

## Open questions

- Which OS do the lab machines run? It decides the capture inputs (Windows `gdigrab`/`dshow`, macOS `avfoundation`, Linux X11 or PipeWire).
- Full-display video via ffmpeg, or page-only via `Page.startScreencast` as a fallback where OS capture is not allowed?
- Transcription: local Whisper or an API? Does the moderator get a separate mic, or is diarization enough?
- Pointer movement: sample it (at what rate) or record only discrete actions?
- Storage: sessions stay local, or upload to a central backend after each session?
- Where does the shared step schema live, so the agent platform, uxrec and scrubline import one definition?
