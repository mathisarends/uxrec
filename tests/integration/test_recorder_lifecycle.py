import asyncio
from datetime import datetime

import pytest

from uxrec.config import Config
from uxrec.recorder import Recorder, new_session_meta
from uxrec.session import create_session, read_json, read_jsonl, write_json

pytestmark = pytest.mark.integration


@pytest.fixture
def recorder(tmp_path):
    config = Config(
        pseudonym="P07",
        consent_ref="CF-12",
        retention_days=90,
        headless=True,
        capture=False,
        start_url="about:blank",
    )
    paths = create_session(tmp_path, "P07", datetime(2026, 12, 9, 14, 30, 12))
    write_json(paths.meta, new_session_meta(paths, config))
    return Recorder(paths, config)


async def test_stop_request_finishes_the_session_folder(recorder):
    await recorder.start()
    assert read_json(recorder.paths.meta)["status"] == "recording"
    profile = recorder.chrome.profile_dir

    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.5, stop.set)
    reason = await recorder.run(stop)
    await recorder.stop(reason)

    meta = read_json(recorder.paths.meta)
    assert (meta["status"], meta["end_reason"]) == ("finished", "stopped")
    assert meta["duration_ms"] >= 500
    assert meta["versions"]["chrome"].startswith("Chrome/")
    assert meta["sync"]["marker_t"] >= 0
    assert meta["counts"]["events"] == len(list(read_jsonl(recorder.paths.events)))
    assert not profile.exists()


async def test_closing_chrome_ends_the_session_with_a_usable_folder(recorder):
    await recorder.start()

    # The participant closes the window, or Chrome crashes.
    recorder.chrome.process.kill()
    reason = await asyncio.wait_for(recorder.run(asyncio.Event()), 10)
    await recorder.stop(reason)

    meta = read_json(recorder.paths.meta)
    assert (meta["status"], meta["end_reason"]) == ("finished", "chrome_exited")
    types = [event["type"] for event in read_jsonl(recorder.paths.events)]
    assert types[0] == "tab_open" and "sync_marker" in types
