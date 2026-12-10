import json
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

import pytest

from uxrec.check import SyncCheck, last_result, save_result
from uxrec.config import Config
from uxrec.recorder import new_session_meta, update_meta
from uxrec.session import create_session, list_sessions, write_json
from uxrec.ui import state
from uxrec.ui.server import make_server


def make_session(sessions, pseudonym, hour, study="checkout", **changes):
    config = Config(pseudonym=pseudonym, consent_ref="CF-12", retention_days=90, study=study)
    paths = create_session(sessions, pseudonym, datetime(2026, 12, 9, hour, 0, 0))
    write_json(paths.meta, new_session_meta(paths, config))
    update_meta(paths, status="finished", end_reason="stopped", duration_ms=754_000, **changes)
    return paths


# --- Prepare --------------------------------------------------------------------------


def test_the_next_pseudonym_follows_the_highest_in_the_study(tmp_path):
    make_session(tmp_path, "P03", 9)
    make_session(tmp_path, "P07", 10)
    make_session(tmp_path, "P41", 11, study="other-study")

    assert state.next_pseudonym(tmp_path, "checkout") == "P08"


def test_the_first_pseudonym_of_a_study_is_p01(tmp_path):
    assert state.next_pseudonym(tmp_path, "checkout") == "P01"


def test_the_sync_check_result_is_kept_for_the_console(tmp_path):
    result = SyncCheck(
        fps=30,
        measured_fps=29.9,
        offset_ms=38,
        click_t=2400,
        expected_video_ms=2438,
        observed_video_ms=2450,
    )

    save_result(tmp_path, result)

    saved = last_result(tmp_path)
    assert (saved["ok"], saved["error_ms"], saved["offset_ms"]) == (True, 12, 38)
    assert saved["at"].endswith("Z")


def test_a_processed_session_shows_as_processed(tmp_path):
    paths = make_session(tmp_path, "P07", 10)
    paths.steps.write_text("", encoding="utf-8")

    assert state.sessions_view(tmp_path)[0]["status"] == "processed"


# --- A recording in progress ----------------------------------------------------------


def test_the_live_view_counts_recent_events_and_never_shows_typed_values(tmp_path):
    paths = make_session(tmp_path, "P07", 10)
    now_ms = time.time() * 1000
    update_meta(paths, status="recording", clock={"wall_ms": now_ms - 60_000})
    events = [
        {"id": 1, "t": 5_000, "type": "click", "target": {"tag": "BUTTON", "text": "Old"}},
        {"id": 2, "t": 50_000, "type": "input", "value": "secret", "target": {"name": "email"}},
        {"id": 3, "t": 55_000, "type": "pointer", "x": 1, "y": 2},
        {"id": 4, "t": 58_000, "type": "navigation", "url": "https://shop.example/cart?x=1"},
    ]
    paths.events.write_text(
        "".join(json.dumps(e) + "\n" for e in events) + '{"id": 5, "t"', encoding="utf-8"
    )

    from uxrec.session import read_json

    view = state.LiveSession(paths).snapshot(tmp_path, read_json(paths.meta), None)

    assert view["browser"]["events_30s"] == 2
    assert [e["text"] for e in view["browser"]["activity"]] == ["Old", "email", "shop.example/cart"]
    assert "secret" not in json.dumps(view)
    assert {"level": "error", "text": "The recorder process is gone"} in view["issues"]


# --- Server ---------------------------------------------------------------------------


@pytest.fixture
def console(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "uxrec.toml").write_text(
        '[study]\nname = "checkout"\nretention_days = 90\nstart_url = "https://shop.example/"\n',
        encoding="utf-8",
    )
    sessions = tmp_path / "sessions"
    server, url = make_server(sessions, None, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    page = urllib.request.urlopen(url).read().decode()
    token = page.split('name="uxrec-token" content="')[1].split('"')[0]
    yield url, token, sessions
    server.shutdown()


def call(url, path, token=None, body=None, host=None, language=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Uxrec-Token"] = token
    if host:
        headers["Host"] = host
    if language:
        headers["Accept-Language"] = language
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url + path.lstrip("/"), data=data, headers=headers)
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def test_the_api_refuses_calls_without_the_page_token(console):
    url, _, _ = console

    assert call(url, "/api/state")[0] == 403
    assert call(url, "/api/start", body={"pseudonym": "P01"})[0] == 403


def test_the_api_refuses_foreign_host_names(console):
    url, token, _ = console

    assert call(url, "/api/state", token, host="evil.example:8765")[0] == 403


def test_studio_localizes_cached_checks_for_each_request(console, monkeypatch):
    url, token, _ = console
    monkeypatch.setattr(
        state,
        "system_checks",
        lambda *_: [state._microphone_check(Config(audio=False))],
    )
    for language, title in [("de-DE", "Mikrofon"), ("en-US", "Microphone"), ("de", "Mikrofon")]:
        status, checks = call(url, "/api/system", token, language=language)
        assert status == 200 and checks[0]["title"] == title


def test_catalogs_share_keys_and_placeholders(console):
    import re

    url, _, _ = console
    de, en = [call(url, f"/locales/{lang}.json")[1] for lang in ("de", "en")]
    assert de.keys() == en.keys()
    for key in de:
        assert set(re.findall(r"{(\w+)}", de[key])) == set(re.findall(r"{(\w+)}", en[key])), key


def test_the_state_suggests_the_next_participant(console):
    url, token, _ = console

    status, view = call(url, "/api/state", token)

    assert status == 200
    assert view["recording"] is None
    assert view["prepare"]["pseudonym"] == "P01"
    assert view["prepare"]["start_url"] == "https://shop.example/"
    assert view["prepare"]["consent_types"] == ["screen", "audio", "keystrokes", "network"]


def test_start_refuses_to_record_without_consent_for_every_data_type(console):
    url, token, sessions = console
    body = {"pseudonym": "P01", "consent_ref": "CF-1", "consent": ["screen", "audio"]}

    status, answer = call(url, "/api/start", token, body)

    assert status == 400
    assert answer["error"] == "consent missing for: keystrokes, network"
    assert list_sessions(sessions) == []


def test_start_refuses_without_a_consent_form_reference(console):
    url, token, sessions = console
    body = {"pseudonym": "P01", "consent": ["screen", "audio", "keystrokes", "network"]}

    status, answer = call(url, "/api/start", token, body)

    assert status == 400
    assert "consent" in answer["error"]
    assert list_sessions(sessions) == []


def test_review_uses_existing_events_and_serves_seekable_media(console):
    url, token, sessions = console
    paths = make_session(sessions, "P07", 10)
    paths.recording.write_bytes(b"0123456789")
    paths.screenshot(3, "png").write_bytes(b"image")
    paths.events.write_text(
        json.dumps(
            {
                "id": 3,
                "t": 1200,
                "type": "input",
                "value": "private text",
                "target": {"name": "email"},
                "screenshot": "screenshots/3.png",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    status, detail = call(url, f"/api/library/local/{paths.id}", token)
    assert status == 200 and "private text" not in json.dumps(detail)
    assert detail["timeline"][0]["image"].endswith("/screenshots/3.png")
    assert call(url, detail["video"])[0] == 403
    with urllib.request.urlopen(url) as page:
        cookie = page.headers["Set-Cookie"].split(";")[0]
    request = urllib.request.Request(
        url.rstrip("/") + detail["video"], headers={"Cookie": cookie, "Range": "bytes=3-5"}
    )
    with urllib.request.urlopen(request) as response:
        assert response.status == 206 and response.read() == b"345"
        assert response.headers["Content-Range"] == "bytes 3-5/10"


def test_archive_mount_handles_duplicate_ids_and_unavailable_storage(tmp_path, monkeypatch):
    from uxrec.ui import library
    from uxrec.ui.server import Console

    archive = tmp_path / "mount"
    monkeypatch.setenv("UXREC_ARCHIVE_DIR", str(archive))
    console = Console(tmp_path / "local", None, "")
    local = make_session(console.sessions_dir, "P07", 10)
    assert len(console.sessions()) == 1 and console.archive_error
    archived = make_session(archive, "P07", 10, study="archived")
    assert {s["source"] for s in console.sessions()} == {"local", "archive"}
    assert console.archive_error is None
    assert library.session(console.library_roots, "archive", local.id) == archived
    with pytest.raises(FileNotFoundError):
        library.media_path(archived, "../session.json")
    with pytest.raises(FileNotFoundError):
        library.session(console.library_roots, "archive", "..")


def test_demo_clip_supports_seeking_without_session_access(console):
    url, _, _ = console
    with urllib.request.urlopen(url + "demo") as demo:
        assert demo.headers.get("Set-Cookie") is None
        assert b'name="uxrec-token" content=""' in demo.read()
    request = urllib.request.Request(url + "demo-reise.mp4", headers={"Range": "bytes=0-31"})
    with urllib.request.urlopen(request) as clip:
        assert clip.status == 206 and len(clip.read()) == 32
