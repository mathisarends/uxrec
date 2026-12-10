# uxrec

uxrec records on-site usability test sessions into one time-aligned session
folder: screen video, think-aloud audio and every browser interaction. Apart
from the consent step, the participant notices nothing: no extension, no
banner, no recorder UI.

The output follows the shape of persona-agent runs (coordinate-based steps, a
screenshot per step, think-aloud as text), so human sessions can serve as a gold
set next to agent runs.

Behaviour and output are fixed in [docs/spec.md](docs/spec.md). This README
describes what is built and how it decides what the spec leaves open.

## Requirements

- Python 3.13 or newer, managed with [uv](https://docs.astral.sh/uv/)
- Google Chrome
- ffmpeg 5.1 or newer on the `PATH`
- For transcripts: an API key of the speech-to-text provider

Recording is implemented and tested on Windows. The capture commands for macOS
(avfoundation) and Linux (X11, PulseAudio) are built and unit-tested but have
not run on those systems yet. Wayland is not supported.

```bash
uv sync
uv run uxrec --help
```

## A session

Study defaults live in `uxrec.toml` in the folder the moderator works in:

```toml
[study]
name = "checkout-2026"
scenario = "guest-checkout"
tasks = ["find-product", "pay"]
retention_days = 90
start_url = "https://app.example/"

[capture]
mic = "Microphone (USB Audio)"   # see: uxrec devices
```

Once per lab machine, check that events and video line up. This opens Chrome on
the display for a few seconds and records it without audio:

```bash
uxrec check
```

Then, per participant:

```bash
uxrec start --pseudonym P07 --consent CF-2026-012   # after the form is signed
uxrec stop
uxrec process latest --language de
```

`start` launches Chrome and the capture in a detached process without a window
and returns; the terminal can be closed. `stop` ends the recording, closes
Chrome and removes its profile. The session also ends cleanly when the
participant closes Chrome.

| Command | Does |
| --- | --- |
| `uxrec start` | Start recording. Refuses without `--consent` and a retention period. |
| `uxrec stop` | Stop the recording and finish the session folder. |
| `uxrec status` | Show whether a session is recording. |
| `uxrec process <session>` | Add sync offset, transcript and steps. |
| `uxrec list` | List sessions with status and retention. |
| `uxrec delete <session>` | Remove a session completely; `--expired` removes all past retention. |
| `uxrec devices` | List microphones and cameras. |
| `uxrec check` | Verify that a click's event time and its video frame agree. |
| `uxrec ui` | Open the moderator console. |

### Moderator console

`uxrec ui` does the same from a window instead of a terminal: prepare and start
a session (with one consent box per captured data type), watch it while it
records, stop it, run the sync check, and process sessions afterwards.

```bash
uxrec ui              # opens the console as an app window on the second display
uxrec ui --no-window  # only serves http://127.0.0.1:8765/
```

The console is a small page served by uxrec itself on 127.0.0.1; no Node or
extra package is needed. It opens in a Chrome instance of its own, without a
debugging port, so it never shows up in the session's event log. Its window
opens on a secondary display when available. On a Windows extended desktop, select
the participant's recording display and the interviewer's display in
**Bildschirmaufteilung** before starting. The studio moves its own window and
the participant's Chrome to those displays. With `--no-window`, move your browser
to the interviewer display yourself. With one display, the studio warns that
the console can appear in the video.

The interviewer studio supports German and English. Choose **Deutsch** or
**English** in the top bar at any time. The studio initially follows the browser
language and remembers an explicit choice on this device. Study content and
participant recordings keep their original language.

The studio shows one downscaled frame per second from the
recorded display. Its microphone meter uses peak levels from the same audio
samples that ffmpeg encodes. The recorder publishes these measurements in
`sessions/.uxrec/live.json` and clears the heartbeat when the session ends.
The studio flags stale images, missing audio measurements, sustained silence
and stalled recordings. The stop dialog identifies the participant before
saving. The last sync check is kept in `sessions/.uxrec/check.json`.

Open `/demo` on the console URL to try a simulated interview with a recorded
travel-booking example. **Demo-Modus** lets you simulate silence, signal loss
or a stalled recording and reset the example. Open `/demo?setup=1` to try
the screen selection before starting. Demo actions stay in the browser tab.

To run the same studio as an Electron desktop app from the repository:

```bash
uv sync
npm ci
npm start       # opens on the secondary display when available
npm run demo    # opens the mock interview
```

The sidebar uses the Scrubline design tokens and has three pages: **Live-Ansicht**,
**Aufnahmen** and **Diagnose**. Stopping an interview from the studio takes
the moderator to the library after the recorder confirms that it has saved.
Selecting a session opens a directly addressable review page with its video
and timestamped steps, with browser events as a fallback for older or
unprocessed sessions. Selecting an action seeks to its video time. Sessions
with screenshots alone can also be reviewed.

To include an existing SeaweedFS archive, mount it on the lab machine and set
`UXREC_ARCHIVE_DIR` to the mounted directory containing the session folders
before starting the console (for example `$env:UXREC_ARCHIVE_DIR = 'S:\sessions'`
in PowerShell). Archived sessions are opened read-only. Recording and
processing continue in the local sessions directory.

A session is named by its id, a unique part of it (`P07`), `latest`, or a path.
Sessions are stored in `./sessions`; change it with `--sessions-dir` or
`UXREC_SESSIONS_DIR`.

## Session folder

```
sessions/20261209-143012-P07/
  session.json      metadata: pseudonym, study, tasks, consent reference, retention,
                    machine, versions, clock, sync offset
  recording.mkv     screen + microphone (+ webcam track if enabled)
  events.jsonl      one browser event per line
  network.jsonl     one request per line, metadata only
  screenshots/      one image per significant action, named by event id
  transcript.json   added by `uxrec process`
  steps.jsonl       added by `uxrec process`
  recorder.log, capture.log
```

Every record carries `t`, milliseconds since session start. Coordinates are CSS
pixels in the top-level viewport, also for clicks inside iframes. The record
shapes are defined in [`src/uxrec/schema.py`](src/uxrec/schema.py).

```json
{"id":412,"t":83412,"type":"click","x":412,"y":288,"button":"left","tab":"T1",
 "url":"https://app.example/checkout","viewport":{"w":1440,"h":900},
 "target":{"ref":"e7","tag":"BUTTON","text":"Continue"},"screenshot":"screenshots/412.png"}
```

- **Events:** `click`, `dblclick`, `contextmenu`, `scroll`, `key`, `input`,
  `change`, `submit`, `focus`, `resize`, `navigation`, `tab_open`, `tab_close`,
  `sync_marker`, and `pointer` when `--pointer-hz` is set.
- **Screenshots** are taken for clicks, context menus, submits, navigations
  (once the page has loaded), Enter, and the first key of a typing burst. They
  are in device pixels; `viewport.dpr` gives the factor to CSS pixels. An event
  line is written before its image, so after a crash a line may name an image
  that does not exist.
- **Network** lines hold URL, method, status, type and timing. Headers and
  bodies are never read.
- **Steps** fold events into one line per action (`click`, `double_click`,
  `right_click`, `type`, `press`, `select`, `scroll`, `navigate`, and a closing
  `done`) with the screenshot, the video time and the speech since the previous
  step.

```json
{"index":7,"t":83412,"t_end":83412,"video_t":83.0,"tab":"T1","url":"https://app.example/checkout",
 "viewport":{"w":1440,"h":900},"action":{"type":"click","x":412,"y":288},
 "target":{"ref":"e7","tag":"BUTTON","text":"Continue"},"screenshot":"screenshots/412.png",
 "speech":"Okay, dann weiter.","navigated_to":"https://app.example/payment","events":[412,413]}
```

## Timing

- `t = 0` is the moment the recorder starts the capture process.
- Page events are stamped in the browser on the page clock, with the time of
  the input event, and converted to session time by the recorder.
- Before the start page opens, the recorder flashes the viewport once (the sync
  marker). `uxrec process` finds that frame in the video and stores
  `sync.offset_ms` in `session.json`: `video time = t + offset_ms`.
- The flash is triggered by a mouse press the recorder sends, so it reaches the
  screen the same way a click's visible effect does.

Known limits:

- Chrome anchors the page clock once per renderer process. On Windows that
  anchor can be off by up to one system timer tick (15.6 ms), so events from
  different sites can disagree by that much.
- Audio and video come from one ffmpeg process, but from two devices that start
  a moment apart. Expect speech to be aligned to a few hundred milliseconds,
  which is enough to assign it to steps, not to single frames.
- The one-frame target needs a capture that holds its frame rate. `uxrec check`
  reports the measured rate.

## Privacy

Recording is unobtrusive, never covert.

- `uxrec start` refuses to record without the reference of the signed consent
  form and a retention period. `session.json` stores the reference and the data
  types captured (screen, audio, webcam, keystrokes, network).
- Password fields, fields with a password or credit-card `autocomplete` hint,
  and everything under an element marked `data-uxrec-mask` never log values.
  Key events there record only that a key was pressed. A password field stays
  masked when a "show password" toggle changes its type.
- Participants appear under a pseudonym; the mapping to a person is kept
  outside the session folder.
- `uxrec list` shows what is past retention; `uxrec delete` removes a session
  completely.
- Chrome runs with a fresh profile per session, removed when the session ends.
- **Transcription sends the session audio to the chosen provider.** That needs
  to be covered by the consent form and a data processing agreement, or skipped
  with `--no-transcript`.

## Transcription

Speech-to-text goes through [vocalbin](https://github.com/mathisarends/vocalbin).
`uxrec.post.transcript` defines what uxrec needs (words with times);
`uxrec.post.vocalbin_stt` is the only module that knows vocalbin and its
providers.

| `--provider` | Model | API key |
| --- | --- | --- |
| `openai` (default) | `whisper-1`, the OpenAI model with word timestamps | `OPENAI_API_KEY` |
| `elevenlabs` | `scribe_v2` | `ELEVENLABS_API_KEY` |

The audio is sent in five-minute chunks. `uxrec process` reuses an existing
`transcript.json`; pass `--retranscribe` to replace it. Moderator and
participant are not told apart yet.

## Decisions on the spec's open questions

| Question | For now |
| --- | --- |
| Lab OS | Windows first: Desktop Duplication (`ddagrab`) for the display, DirectShow for the microphone, GDI as fallback. |
| Full display or page screencast | Full display through ffmpeg. No `Page.startScreencast` fallback. |
| Displays | The CLI defaults to the primary display. On Windows, the presenter selection or `--display DISPLAY2` targets a named display using its GDI capture rectangle. `--display all` records the whole desktop. Video taller than 1080 px is scaled down (`[capture] video_height`). |
| Transcription | A provider API through vocalbin; no diarization. |
| Pointer movement | Off by default; `--pointer-hz` samples it. |
| Storage | Session folders on disk. The studio can also read a mounted SeaweedFS archive. |
| Shared step schema | Defined in `src/uxrec/schema.py` until it has a shared home. |

## Not verified yet

- **The one-frame acceptance check has not passed reliably on the development
  machine.** With an earlier version of the sync marker, three of four clean
  runs were within one frame (errors of +22, −6 and −25 ms at 33 ms per frame)
  and one was not (−67 ms); the capture ran at 21–28 fps instead of 30 on a
  5120×2160 display under load. The marker has been reworked since and has not
  been measured again. Run `uxrec check` on the lab machine.
- Transcription has only run against stubbed provider responses, not against
  the real APIs.
- Microphone and webcam capture are built into the ffmpeg command but have not
  been recorded on a real device.
- Prerendered pages (speculation rules) are handled in code but not covered by
  a test.

## Development

```bash
uv run pytest                  # unit tests
uv run pytest -m integration   # drives a headless Chrome and ffmpeg; nothing shows on screen
uv run pytest -m acceptance    # opens Chrome on the real display and records it
uv run ruff check . && uv run ruff format --check .
```

Remote sessions will need a browser extension as a second producer of the same
format. `src/uxrec/listener.js` is written for that: it does not know how it is
injected and hands its payloads to a function named in its config.
