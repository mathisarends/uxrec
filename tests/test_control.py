import os
from datetime import datetime

from uxrec import control
from uxrec.config import Config
from uxrec.recorder import new_session_meta, update_meta
from uxrec.session import create_session, read_json, write_json

CONFIG = Config(pseudonym="P07", consent_ref="CF-12", retention_days=90, study="checkout")


def make_session(sessions_dir, status="recording"):
    paths = create_session(sessions_dir, "P07", datetime(2026, 12, 9, 14, 30, 12))
    write_json(paths.meta, new_session_meta(paths, CONFIG))
    update_meta(paths, status=status)
    return paths


def test_session_json_documents_consent_and_retention(tmp_path):
    paths = make_session(tmp_path)

    meta = read_json(paths.meta)
    assert meta["pseudonym"] == "P07"
    assert meta["consent"] == {
        "ref": "CF-12",
        "data_types": ["screen", "audio", "keystrokes", "network"],
    }
    assert meta["retention"]["days"] == 90
    assert meta["versions"]["uxrec"]
    assert Config.from_dict(meta["config"]) == CONFIG


def test_update_meta_merges_nested_blocks(tmp_path):
    paths = make_session(tmp_path)

    update_meta(paths, versions={"chrome": "Chrome/158"}, sync={"marker_t": 300})
    update_meta(paths, sync={"offset_ms": -412})

    meta = read_json(paths.meta)
    assert meta["versions"]["chrome"] == "Chrome/158" and "uxrec" in meta["versions"]
    assert meta["sync"] == {"marker_t": 300, "offset_ms": -412}


def test_no_active_file_means_nothing_is_recording(tmp_path):
    assert control.read_active(tmp_path) is None
    assert not control.is_recording(None)


def test_this_process_counts_as_a_live_recorder():
    assert control.is_recording({"pid": os.getpid(), "process": "python.exe"})


def test_a_dead_recorder_is_not_recording():
    # Pids are far below this on every platform.
    assert not control.is_recording({"pid": 2**31 - 2, "process": "python.exe"})


def test_recover_closes_the_session_of_a_dead_recorder(tmp_path):
    paths = make_session(tmp_path)
    profile = tmp_path / "chrome-profile"
    profile.mkdir()
    (profile / "Cookies").write_text("session=secret")
    control._write_active(
        tmp_path,
        {
            "session": paths.id,
            "dir": str(paths.root),
            "pid": 2**31 - 2,
            "capture_pid": None,
            "chrome_pid": None,
            "chrome_profile": str(profile),
        },
    )

    recovered = control.recover(tmp_path, control.read_active(tmp_path))

    meta = read_json(recovered.meta)
    assert (meta["status"], meta["end_reason"]) == ("crashed", "recorder_crashed")
    assert control.read_active(tmp_path) is None
    # The participant's sign-ins must not outlive the session.
    assert not profile.exists()


def test_recover_leaves_a_finished_session_as_it_is(tmp_path):
    paths = make_session(tmp_path, status="finished")
    control._write_active(tmp_path, {"session": paths.id, "dir": str(paths.root), "pid": 0})

    control.recover(tmp_path, control.read_active(tmp_path))

    assert read_json(paths.meta)["status"] == "finished"


def test_only_processes_the_recorder_started_are_ended(monkeypatch):
    killed = []
    monkeypatch.setattr(control.os, "kill", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(control, "process_name", lambda pid: "explorer.exe")

    # The pid was recycled by an unrelated program.
    control._end_process(4242, "ffmpeg")

    assert killed == []
