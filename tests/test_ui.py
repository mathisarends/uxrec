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


def call(url, path, token=None, body=None, host=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Uxrec-Token"] = token
    if host:
        headers["Host"] = host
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
