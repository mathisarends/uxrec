from datetime import date, datetime

import pytest

from uxrec.session import (
    JsonlWriter,
    SessionError,
    SessionPaths,
    create_session,
    delete_session,
    find_session,
    is_expired,
    list_sessions,
    new_session_id,
    read_json,
    read_jsonl,
    retention,
    write_json,
)


def make_session(sessions_dir, pseudonym, when):
    paths = create_session(sessions_dir, pseudonym, when)
    write_json(paths.meta, {"id": paths.id, "pseudonym": pseudonym})
    return paths


def test_session_id_names_time_and_pseudonym():
    assert new_session_id("P07", datetime(2026, 12, 9, 14, 30, 12)) == "20261209-143012-P07"


@pytest.mark.parametrize("pseudonym", ["", "Jane Doe", "../P07", "p" * 33])
def test_pseudonym_must_be_safe_as_folder_name(pseudonym):
    with pytest.raises(SessionError):
        new_session_id(pseudonym)


def test_create_session_lays_out_the_folder(tmp_path):
    paths = create_session(tmp_path / "sessions", "P07", datetime(2026, 12, 9, 14, 30, 12))

    assert paths.root.is_dir()
    assert paths.screenshots.is_dir()
    assert paths.relative(paths.screenshot(412, "png")) == "screenshots/412.png"


def test_jsonl_writer_flushes_every_line(tmp_path):
    writer = JsonlWriter(tmp_path / "events.jsonl")
    writer.write({"id": 1, "text": "Weiter →"})
    writer.write({"id": 2})

    # Read while the writer is still open, as after a crash.
    assert list(read_jsonl(writer.path)) == [{"id": 1, "text": "Weiter →"}, {"id": 2}]
    assert writer.count == 2
    writer.close()


def test_read_jsonl_skips_a_line_truncated_by_a_crash(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_text('{"id":1}\n{"id":2}\n{"id":3,"ty', encoding="utf-8")

    assert [record["id"] for record in read_jsonl(path)] == [1, 2]


def test_write_json_replaces_the_file(tmp_path):
    path = tmp_path / "session.json"
    write_json(path, {"status": "recording"})
    write_json(path, {"status": "finished"})

    assert read_json(path) == {"status": "finished"}
    assert list(tmp_path.iterdir()) == [path]


def test_find_session_by_id_fragment_path_and_latest(tmp_path):
    first = make_session(tmp_path, "P07", datetime(2026, 12, 9, 9, 0, 0))
    second = make_session(tmp_path, "P08", datetime(2026, 12, 9, 10, 0, 0))

    assert find_session(tmp_path, first.id) == first
    assert find_session(tmp_path, "P08") == second
    assert find_session(tmp_path, "latest") == second
    assert find_session(tmp_path, str(first.root)).id == first.id
    assert list_sessions(tmp_path) == [first, second]


def test_find_session_rejects_ambiguous_and_unknown_references(tmp_path):
    make_session(tmp_path, "P07", datetime(2026, 12, 9, 9, 0, 0))
    make_session(tmp_path, "P08", datetime(2026, 12, 9, 10, 0, 0))

    with pytest.raises(SessionError, match="several"):
        find_session(tmp_path, "20261209")
    with pytest.raises(SessionError, match="no session"):
        find_session(tmp_path, "P99")


def test_retention_period_decides_expiry():
    block = retention(90, date(2026, 12, 9))

    assert block == {"days": 90, "delete_after": "2027-03-09"}
    assert not is_expired({"retention": block}, date(2027, 3, 9))
    assert is_expired({"retention": block}, date(2027, 3, 10))
    assert not is_expired({})


def test_delete_removes_the_session_completely(tmp_path):
    paths = make_session(tmp_path, "P07", datetime(2026, 12, 9, 9, 0, 0))
    (paths.screenshots / "1.png").write_bytes(b"png")

    delete_session(paths)

    assert not paths.root.exists()


def test_delete_refuses_folders_that_are_not_sessions(tmp_path):
    (tmp_path / "documents").mkdir()

    with pytest.raises(SessionError):
        delete_session(SessionPaths(tmp_path / "documents"))
    assert (tmp_path / "documents").is_dir()
