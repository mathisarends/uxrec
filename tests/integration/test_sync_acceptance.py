"""The acceptance test of the spec's timing section.

It opens Chrome on the real display and records the screen for a few seconds,
so it only runs when asked for: ``pytest -m acceptance``.
"""

import pytest

from uxrec.check import run_sync_check

pytestmark = pytest.mark.acceptance


async def test_click_event_and_its_video_frame_agree_within_one_frame(tmp_path):
    result, _ = await run_sync_check(tmp_path)

    assert result.measured_fps >= result.fps * 0.9, "the capture drops frames"
    assert abs(result.error_ms) <= result.frame_ms
