from datetime import datetime

import pytest

from uxrec import cli
from uxrec.config import Config
from uxrec.recorder import new_session_meta, update_meta
from uxrec.session import create_session, list_sessions, write_json


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    # Keep a uxrec.toml of the working directory out of the tests.
    monkeypatch.chdir(tmp_path)
    return tmp_path / "sessions"


def run(sessions, *arguments):
    return cli.main(["--sessions-dir", str(sessions), *arguments])


def make_session(sessions, pseudonym, hour, retention_days=90):
    config = Config(pseudonym=pseudonym, consent_ref="CF-12", retention_days=retention_days)
    paths = create_session(sessions, pseudonym, datetime(2026, 12, 9, hour, 0, 0))
    write_json(paths.meta, new_session_meta(paths, config))
    update_meta(paths, status="finished", duration_ms=754_000)
    return paths


def test_start_refuses_to_record_without_consent(sessions, capsys):
    code = run(sessions, "start", "--pseudonym", "P07", "--retention-days", "90")

    assert code == 1
    assert "consent" in capsys.readouterr().err
    assert list_sessions(sessions) == []


def test_start_refuses_to_record_without_retention_period(sessions, capsys):
    code = run(sessions, "start", "--pseudonym", "P07", "--consent", "CF-12")

    assert code == 1
    assert "retention" in capsys.readouterr().err
    assert list_sessions(sessions) == []


def test_stop_without_a_recording_says_so(sessions, capsys):
    assert run(sessions, "stop") == 1
    assert "no session is recording" in capsys.readouterr().err


def test_list_shows_duration_and_retention(sessions, capsys):
    make_session(sessions, "P07", 9)

    assert run(sessions, "list") == 0

    line = capsys.readouterr().out.strip()
    assert line.startswith("20261209-090000-P07")
    assert "finished" in line and "0:12:34" in line and "keep until" in line


def test_delete_removes_the_session_completely(sessions):
    kept = make_session(sessions, "P07", 9)
    removed = make_session(sessions, "P08", 10)

    assert run(sessions, "delete", "P08", "--yes") == 0

    assert not removed.root.exists()
    assert kept.root.exists()


def test_delete_asks_before_removing(sessions, monkeypatch):
    paths = make_session(sessions, "P07", 9)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")

    assert run(sessions, "delete", "P07") == 1
    assert paths.root.exists()


def test_delete_expired_removes_only_sessions_past_retention(sessions):
    kept = make_session(sessions, "P07", 9)
    expired = make_session(sessions, "P08", 10)
    update_meta(expired, retention={"delete_after": "2020-01-01"})

    assert run(sessions, "delete", "--expired", "--yes") == 0

    assert not expired.root.exists()
    assert kept.root.exists()


def test_delete_unknown_session_is_an_error(sessions, capsys):
    make_session(sessions, "P07", 9)

    assert run(sessions, "delete", "P99", "--yes") == 1
    assert "no session matches" in capsys.readouterr().err
