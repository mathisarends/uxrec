import asyncio

import pytest

from uxrec.session import read_jsonl

pytestmark = pytest.mark.integration


async def test_click_is_recorded_with_viewport_coordinates_and_screenshot(recording):
    await recording.open("form.html")

    await recording.click(150, 130)
    (click,) = await recording.wait_for("click")

    assert (click["x"], click["y"], click["button"]) == (150, 130, "left")
    assert click["tab"] == "T1"
    assert click["url"].endswith("form.html")
    assert click["viewport"]["w"] > 0
    # The click landed on the span; the button around it is the target.
    assert click["target"]["tag"] == "BUTTON"
    assert click["target"]["text"] == "Continue"
    assert click["screenshot"] == f"screenshots/{click['id']}.png"
    await asyncio.sleep(0.5)
    assert (recording.paths.root / click["screenshot"]).read_bytes().startswith(b"\x89PNG")


async def test_event_time_is_session_time(recording):
    await recording.open("form.html")
    before = recording.recorder._clock.now()

    await recording.click(150, 130)
    (click,) = await recording.wait_for("click")

    assert before - 50 <= click["t"] <= recording.recorder._clock.now() + 50


async def test_clicks_by_page_scripts_are_not_user_actions(recording):
    await recording.open("form.html")

    await recording.evaluate("scriptedClick()")
    await recording.click(150, 130)
    await recording.wait_for("click")
    await asyncio.sleep(0.2)

    assert len(recording.events("click")) == 1


async def test_typing_records_keys_and_the_value(recording):
    await recording.open("form.html")

    await recording.click(150, 210)
    await recording.type("ada")
    (entered,) = await recording.wait_for("input")

    keys = recording.events("key")
    assert [key["key"] for key in keys] == ["a", "d", "a"]
    assert entered["value"] == "ada"
    assert entered["target"]["name"] == "email"
    assert "value" not in entered["target"]
    # Typing is one action: only its first key gets a screenshot.
    assert ["screenshot" in key for key in keys] == [True, False, False]


async def test_password_fields_never_log_values(recording):
    await recording.open("form.html")
    box = await recording.evaluate(
        "(() => { const r = document.getElementById('password').getBoundingClientRect();"
        " return [r.x + 5, r.y + 5]; })()"
    )

    await recording.click(*box)
    await recording.type("hunter2")
    (entered,) = await recording.wait_for("input")

    keys = recording.events("key")
    assert len(keys) == 7
    assert all(key["masked"] and "key" not in key and "code" not in key for key in keys)
    assert entered["masked"] is True
    assert "value" not in entered
    assert "hunter2" not in recording.paths.events.read_text(encoding="utf-8")


async def test_a_password_field_stays_masked_when_its_type_changes(recording):
    await recording.open("form.html")
    box = await recording.evaluate(
        "(() => { const r = document.getElementById('password').getBoundingClientRect();"
        " return [r.x + 5, r.y + 5]; })()"
    )
    await recording.click(*box)
    await recording.type("a")

    await recording.evaluate("document.getElementById('password').type = 'text'")
    await recording.type("bc")
    await recording.wait_for("input")
    await asyncio.sleep(0.6)

    assert all("key" not in key for key in recording.events("key"))
    assert all("value" not in entered for entered in recording.events("input"))


async def test_elements_marked_with_the_mask_attribute_never_log_values(recording):
    await recording.open("form.html")
    box = await recording.evaluate(
        "(() => { const r = document.getElementById('iban').getBoundingClientRect();"
        " return [r.x + 5, r.y + 5]; })()"
    )

    await recording.click(*box)
    await recording.type("DE89")
    (entered,) = await recording.wait_for("input")

    assert entered["masked"] is True and "value" not in entered
    assert "DE89" not in recording.paths.events.read_text(encoding="utf-8")


async def test_scroll_gesture_becomes_one_event(recording):
    await recording.open("form.html")

    await recording.page.input.dispatch_mouse_event(type="mouseMoved", x=300, y=300)
    for _ in range(3):
        await recording.page.input.dispatch_mouse_event(
            type="mouseWheel", x=300, y=300, delta_x=0, delta_y=120
        )
    (scroll,) = await recording.wait_for("scroll")
    await asyncio.sleep(0.4)

    assert len(recording.events("scroll")) == 1
    assert scroll["dy"] > 0 and scroll["scroll_y"] == scroll["dy"]
    assert (scroll["x"], scroll["y"]) == (300, 300)


async def test_click_in_a_same_origin_iframe_uses_top_level_coordinates(recording):
    await recording.open("form.html")

    # The frame's viewport starts at (405, 305): its position plus its border.
    await recording.click(405 + 30, 305 + 40)
    (click,) = await recording.wait_for("click")

    assert (click["x"], click["y"]) == (435, 345)
    assert click["target"]["text"] == "Inner"
    assert click["url"].endswith("form.html")
    assert click["frame_url"] == "about:srcdoc"
    assert "frame_local" not in click


async def test_click_in_cross_origin_iframes_uses_top_level_coordinates(recording, page_servers):
    first, second = page_servers
    other_site = f"http://localhost:{first}/inner.html"
    other_port = f"http://127.0.0.1:{second}/inner.html"
    await recording.recorder.navigate(
        recording.tab,
        f"http://127.0.0.1:{first}/frames.html?site={other_site}&port={other_port}",
    )
    await recording.wait_for("navigation")
    await asyncio.sleep(1.5)

    # Each frame's viewport starts at its position plus its 5px border.
    await recording.click(405 + 30, 105 + 40)
    await recording.click(405 + 30, 405 + 40)
    in_other_site, in_other_port = await recording.wait_for("click", 2)

    assert (in_other_site["x"], in_other_site["y"]) == (435, 145)
    assert in_other_site["frame_url"] == other_site
    assert (in_other_port["x"], in_other_port["y"]) == (435, 445)
    assert in_other_port["frame_url"] == other_port
    for click in (in_other_site, in_other_port):
        assert click["target"]["text"] == "Pay"
        assert click["url"].startswith(f"http://127.0.0.1:{first}/frames.html")
        assert click["viewport"]["w"] > 400
        assert "frame_local" not in click
        assert click["screenshot"]


async def test_new_tabs_are_recorded_and_get_the_listener(recording):
    await recording.open("form.html")

    await recording.click(110, 608)
    opened = (await recording.wait_for("tab_open", 2, timeout_s=10))[1]

    assert opened["tab"] == "T2"
    await asyncio.sleep(0.5)
    popup = recording.recorder.page_session("T2")
    await popup.input.dispatch_mouse_event(
        type="mousePressed", x=50, y=50, button="left", click_count=1
    )
    await popup.input.dispatch_mouse_event(
        type="mouseReleased", x=50, y=50, button="left", click_count=1
    )
    clicks = await recording.wait_for("click", 2)
    assert clicks[-1]["tab"] == "T2"


async def test_navigation_and_network_are_recorded(recording):
    await recording.open("form.html")

    navigation = recording.events("navigation")[-1]
    assert navigation["url"].endswith("form.html")
    assert navigation["initiator"] == "recorder"

    await recording.evaluate("history.pushState({}, '', '#step-2')")
    same_document = (await recording.wait_for("navigation", 2))[-1]
    assert same_document["url"].endswith("#step-2") and same_document["same_document"] is True

    await recording.recorder.stop()
    requests = list(read_jsonl(recording.paths.network))
    document = next(record for record in requests if record["url"].endswith("form.html"))
    assert document["method"] == "GET"
    assert document["resource_type"] == "Document"
    assert document["t_end"] >= document["t"]
    assert not any("headers" in record for record in requests)


async def test_sync_marker_is_an_event_on_the_session_clock(recording):
    t = await recording.recorder.flash_sync_marker(recording.tab)

    (marker,) = recording.events("sync_marker")
    assert marker["t"] == t
    assert 0 <= t <= recording.recorder._clock.now()


async def test_the_press_that_triggers_the_sync_marker_is_not_recorded(recording):
    await recording.recorder.flash_sync_marker(recording.tab)
    await recording.open("form.html")
    await recording.click(150, 130)
    await recording.wait_for("click")

    # Only the participant's click, and the marker left no overlay behind.
    assert len(recording.events("click")) == 1
    assert await recording.evaluate("document.querySelectorAll('div[style*=fixed]').length") == 0
