from itertools import count

import pytest

from uxrec.post.steps import build_steps

URL = "https://app.example/checkout"
VIEWPORT = {"w": 1440, "h": 900}


@pytest.fixture
def event():
    """Builds events with increasing ids."""
    ids = count(1)

    def build(t, type, **fields):
        base = {
            "id": next(ids),
            "t": t,
            "type": type,
            "tab": "T1",
            "url": URL,
            "viewport": VIEWPORT,
        }
        return base | fields

    return build


def field(ref="e1", **hint):
    return {"ref": ref, "tag": "INPUT"} | hint


def actions(events, **options):
    return [step["action"] for step in build_steps(events, [], end_t=60_000, **options)]


def test_click_becomes_a_coordinate_step_with_its_screenshot(event):
    click = event(
        83_412,
        "click",
        x=412,
        y=288,
        button="left",
        target={"ref": "e7", "tag": "BUTTON", "text": "Continue"},
        screenshot="screenshots/1.png",
    )

    step, done = build_steps([click], [], end_t=90_000, offset_ms=-412)

    assert step == {
        "index": 1,
        "t": 83_412,
        "t_end": 83_412,
        "video_t": 83.0,
        "tab": "T1",
        "url": URL,
        "viewport": VIEWPORT,
        "action": {"type": "click", "x": 412, "y": 288},
        "target": {"ref": "e7", "tag": "BUTTON", "text": "Continue"},
        "screenshot": "screenshots/1.png",
        "speech": "",
        "events": [1],
    }
    assert done["action"] == {"type": "done"} and done["t"] == 90_000


def test_typing_folds_keys_into_one_step_with_the_final_value(event):
    events = [
        event(1000, "key", key="a", target=field(), screenshot="screenshots/1.png"),
        event(1100, "key", key="d", target=field()),
        event(1150, "key", key="x", target=field()),
        event(1300, "key", key="Backspace", target=field()),
        event(1400, "key", key="a", target=field()),
        event(1400, "input", value="ada", target=field()),
    ]

    step, _ = build_steps(events, [], end_t=5000)

    assert step["action"] == {"type": "type", "text": "ada"}
    assert (step["t"], step["t_end"]) == (1000, 1400)
    assert step["screenshot"] == "screenshots/1.png"
    assert step["events"] == [1, 2, 3, 4, 5, 6]


def test_typing_without_a_reported_value_uses_the_keys(event):
    canvas = {"ref": "e3", "tag": "CANVAS"}
    events = [
        event(1000, "key", key="H", modifiers=["Shift"], target=canvas),
        event(1100, "key", key="x", target=canvas),
        event(1200, "key", key="Backspace", target=canvas),
        event(1300, "key", key="i", target=canvas),
    ]

    assert actions(events)[0] == {"type": "type", "text": "Hi"}


def test_masked_typing_has_no_text(event):
    password = field("e2", type="password", masked=True)
    events = [
        event(1000, "key", masked=True, target=password),
        event(1100, "key", masked=True, target=password),
        event(1500, "input", masked=True, target=password),
    ]

    assert actions(events)[0] == {"type": "type", "text": None, "masked": True}


def test_alt_gr_characters_are_typing_not_shortcuts(event):
    events = [event(1000, "key", key="@", modifiers=["Control", "Alt"], target=field())]

    assert actions(events)[0] == {"type": "type", "text": "@"}


def test_special_keys_and_shortcuts_are_press_steps(event):
    events = [
        event(1000, "key", key="a", modifiers=["Control"], target=field()),
        event(2000, "key", key="Tab", modifiers=["Shift"], target=field()),
        event(3000, "key", key="Shift", target=field()),
        event(3100, "key", key="Enter", target=field()),
    ]

    assert actions(events)[:-1] == [
        {"type": "press", "keys": "Control+a"},
        {"type": "press", "keys": "Shift+Tab"},
        {"type": "press", "keys": "Enter"},
    ]


def test_value_committed_after_enter_updates_the_typing_step(event):
    events = [
        event(1000, "key", key="m", target=field()),
        event(1100, "key", key="Enter", target=field()),
        event(1101, "change", value="moon atlas", target=field()),
    ]

    assert actions(events)[:-1] == [
        {"type": "type", "text": "moon atlas"},
        {"type": "press", "keys": "Enter"},
    ]


def test_typing_in_two_fields_is_two_steps(event):
    events = [
        event(1000, "key", key="a", target=field("e1")),
        event(1200, "input", value="a", target=field("e1")),
        event(2000, "key", key="b", target=field("e2")),
        event(2200, "input", value="b", target=field("e2")),
    ]

    assert actions(events)[:-1] == [{"type": "type", "text": "a"}, {"type": "type", "text": "b"}]


def test_text_that_arrives_without_keys_is_a_typing_step(event):
    events = [event(1000, "change", value="2026-12-24", target=field(type="date"))]

    assert actions(events)[0] == {"type": "type", "text": "2026-12-24"}


def test_select_change_is_a_select_step(event):
    select = {"ref": "e4", "tag": "SELECT", "name": "plan"}
    events = [
        event(1000, "click", x=10, y=10, button="left", target=select),
        event(2000, "input", value="pro", text="Pro", target=select),
        event(2000, "change", value="pro", text="Pro", target=select),
    ]

    assert actions(events)[:-1] == [
        {"type": "click", "x": 10, "y": 10},
        {"type": "select", "value": "pro", "text": "Pro"},
    ]


def test_checkbox_change_is_covered_by_its_click(event):
    checkbox = field("e5", type="checkbox")
    events = [
        event(1000, "click", x=10, y=10, button="left", target=checkbox),
        event(1001, "input", checked=True, value="on", target=checkbox),
        event(1001, "change", checked=True, value="on", target=checkbox),
    ]

    assert [action["type"] for action in actions(events)] == ["click", "done"]


def test_double_click_replaces_its_two_clicks(event):
    events = [
        event(1000, "click", x=50, y=60, button="left", screenshot="screenshots/1.png"),
        event(1150, "click", x=50, y=60, button="left", screenshot="screenshots/2.png"),
        event(1151, "dblclick", x=50, y=60, button="left"),
    ]

    step, _ = build_steps(events, [], end_t=5000)

    assert step["action"] == {"type": "double_click", "x": 50, "y": 60}
    assert step["t"] == 1000
    assert step["screenshot"] == "screenshots/1.png"
    assert step["events"] == [1, 2, 3]


def test_right_and_middle_clicks_keep_their_button(event):
    events = [
        event(1000, "contextmenu", x=5, y=6, button="right"),
        event(2000, "click", x=7, y=8, button="middle"),
    ]

    assert actions(events)[:-1] == [
        {"type": "right_click", "x": 5, "y": 6},
        {"type": "click", "x": 7, "y": 8, "button": "middle"},
    ]


def test_scroll_bursts_of_one_gesture_merge(event):
    events = [
        event(1000, "scroll", x=300, y=400, dx=0, dy=240, scroll_y=240, duration_ms=300),
        event(1900, "scroll", x=300, y=400, dx=0, dy=360, scroll_y=600, duration_ms=200),
        event(6000, "scroll", x=300, y=400, dx=0, dy=-600, scroll_y=0, duration_ms=250),
    ]

    down, up, _ = build_steps(events, [], end_t=9000)

    assert down["action"] == {"type": "scroll", "x": 300, "y": 400, "dx": 0, "dy": 600}
    assert (down["t"], down["t_end"]) == (1000, 2100)
    assert up["action"]["dy"] == -600


def test_navigation_after_an_action_is_its_consequence(event):
    events = [
        event(1000, "click", x=10, y=10, button="left"),
        event(1400, "navigation", url="https://app.example/login?next=cart"),
        event(1900, "navigation", url="https://app.example/cart"),
    ]

    step, _ = build_steps(events, [], end_t=5000)

    assert step["action"]["type"] == "click"
    assert step["navigated_to"] == "https://app.example/cart"
    assert step["events"] == [1, 2, 3]


def test_navigation_without_a_preceding_action_is_a_step(event):
    events = [
        event(1000, "click", x=10, y=10, button="left"),
        # Long after the click: the address bar or the back button.
        event(9000, "navigation", url="https://app.example/help"),
    ]

    assert actions(events)[:-1] == [
        {"type": "click", "x": 10, "y": 10},
        {"type": "navigate", "url": "https://app.example/help"},
    ]


def test_the_start_page_opened_by_the_recorder_is_not_a_step(event):
    events = [event(300, "navigation", url=URL, initiator="recorder")]

    assert actions(events) == [{"type": "done"}]


def test_navigation_in_another_tab_does_not_belong_to_the_click(event):
    events = [
        event(1000, "click", x=10, y=10, button="left"),
        event(1200, "navigation", url="https://other.example/", tab="T2"),
    ]

    steps = build_steps(events, [], end_t=5000)

    assert "navigated_to" not in steps[0]
    assert steps[1]["action"] == {"type": "navigate", "url": "https://other.example/"}
    assert steps[1]["tab"] == "T2"


def test_events_that_are_not_actions_are_left_out(event):
    events = [
        event(100, "tab_open"),
        event(200, "sync_marker"),
        event(300, "focus", target=field()),
        event(400, "pointer", x=1, y=2),
        event(500, "resize"),
        event(600, "submit"),
    ]

    assert actions(events) == [{"type": "done"}]


def test_events_are_ordered_by_time_not_by_arrival(event):
    # A scroll is reported when it ends but stamped when it began.
    click = event(2000, "click", x=10, y=10, button="left")
    scroll = event(1000, "scroll", dx=0, dy=100, duration_ms=500)

    assert [action["type"] for action in actions([click, scroll])] == ["scroll", "click", "done"]


def test_speech_goes_to_the_step_it_leads_up_to(event):
    events = [
        event(5000, "click", x=10, y=10, button="left"),
        event(9000, "click", x=20, y=20, button="left"),
    ]
    words = [
        {"text": "Where", "t": 1000},
        {"text": "now?", "t": 1400},
        {"text": "Ah,", "t": 6000},
        {"text": "here.", "t": 8999},
        {"text": "Done.", "t": 9500},
    ]

    first, second, done = build_steps(events, words, end_t=12_000)

    assert first["speech"] == "Where now?"
    assert second["speech"] == "Ah, here."
    assert done["speech"] == "Done."


def test_session_without_actions_keeps_its_speech(event):
    (done,) = build_steps([], [{"text": "Hm.", "t": 2000}], end_t=4000)

    assert done["action"] == {"type": "done"}
    assert done["speech"] == "Hm."


def test_video_time_is_unknown_without_a_sync_offset(event):
    step, _ = build_steps([event(1000, "click", x=1, y=1, button="left")], [], end_t=2000)

    assert step["video_t"] is None


def test_screenshot_that_was_never_written_is_dropped(event):
    click = event(1000, "click", x=1, y=1, button="left", screenshot="screenshots/1.png")

    step, _ = build_steps([click], [], end_t=2000, has_screenshot=lambda path: False)

    assert step["screenshot"] is None
