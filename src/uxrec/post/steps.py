"""Assembling ``steps.jsonl``: what the participant did, in the shape of an agent run.

An agent step is one action with the screenshot it was decided on and the
reasoning behind it. The human counterpart is one action, the screenshot taken
with it, and what the participant said while getting there.

Raw events are finer than actions: typing a word is a dozen key events, a
scroll gesture several bursts, a double click two clicks. This module folds
them into one step each.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

_MODIFIER_KEYS = frozenset({"Shift", "Control", "Alt", "Meta", "AltGraph", "CapsLock"})
_EDITING_KEYS = frozenset({"Backspace", "Delete"})

_DOUBLE_CLICK_MS = 1000
_SCROLL_MERGE_MS = 1000
_TYPING_RESUME_MS = 5000
# A navigation this soon after an action is its consequence, not a new action;
# redirects that follow the first navigation closely belong to it as well.
_NAVIGATION_AFTER_ACTION_MS = 3000
_NAVIGATION_AFTER_NAVIGATION_MS = 1500

_CAUSES_NAVIGATION = frozenset(
    {"click", "double_click", "right_click", "type", "press", "select", "navigate"}
)


@dataclass(slots=True)
class _Draft:
    """A step while events are still being folded into it."""

    action: dict[str, Any]
    first: dict[str, Any]
    t: int
    t_end: int
    events: list[dict[str, Any]] = field(default_factory=list)
    navigated_to: str | None = None
    last_navigation_t: int | None = None
    target_key: tuple[Any, ...] | None = None
    typed: list[str] = field(default_factory=list)
    has_value: bool = False

    @property
    def kind(self) -> str:
        return self.action["type"]

    @property
    def tab(self) -> str | None:
        return self.first.get("tab")

    def add(self, event: dict[str, Any]) -> None:
        self.events.append(event)
        self.t_end = max(self.t_end, event["t"])


def _target_key(event: dict[str, Any]) -> tuple[Any, ...]:
    target = event.get("target") or {}
    return (event.get("tab"), event.get("frame_url"), target.get("ref"))


def _is_typing(event: dict[str, Any]) -> bool:
    """Whether a key press enters or edits text, rather than commanding something."""
    if event.get("masked"):
        return True
    key = event.get("key", "")
    modifiers = set(event.get("modifiers") or ())
    # AltGr, which German keyboards need for @ and €, reports as Control+Alt.
    alt_graph = {"Control", "Alt"} <= modifiers
    commanding = bool(modifiers & {"Control", "Alt", "Meta"}) and not alt_graph
    if commanding:
        return False
    return len(key) == 1 or key in _EDITING_KEYS


def _key_combination(event: dict[str, Any]) -> str:
    order = ["Control", "Alt", "Shift", "Meta"]
    modifiers = [name for name in order if name in (event.get("modifiers") or ())]
    return "+".join([*modifiers, event.get("key", "")])


class _Assembler:
    def __init__(self) -> None:
        self.drafts: list[_Draft] = []
        self._typing: dict[tuple[Any, ...], _Draft] = {}

    def _open(self, event: dict[str, Any], action: dict[str, Any]) -> _Draft:
        draft = _Draft(action=action, first=event, t=event["t"], t_end=event["t"], events=[event])
        self.drafts.append(draft)
        return draft

    def _last(self, tab: str | None = None) -> _Draft | None:
        for draft in reversed(self.drafts):
            if tab is None or draft.tab == tab:
                return draft
        return None

    # --- Pointer ----------------------------------------------------------------------

    def click(self, event: dict[str, Any]) -> None:
        self._open(event, _pointer_action("click", event))

    def context_menu(self, event: dict[str, Any]) -> None:
        self._open(event, _pointer_action("right_click", event))

    def double_click(self, event: dict[str, Any]) -> None:
        # The two clicks that make up a double click were recorded on their own.
        merged: list[_Draft] = []
        while self.drafts and len(merged) < 2:
            last = self.drafts[-1]
            recent = event["t"] - last.t <= _DOUBLE_CLICK_MS
            if last.kind != "click" or last.tab != event.get("tab") or not recent:
                break
            merged.append(self.drafts.pop())
        first = merged[-1].first if merged else event
        draft = self._open(first, _pointer_action("double_click", event))
        for clicked in reversed(merged):
            draft.events.extend(e for e in clicked.events if e is not first)
        draft.add(event)

    # --- Keys and values --------------------------------------------------------------

    def key(self, event: dict[str, Any]) -> None:
        if event.get("key") in _MODIFIER_KEYS:
            return
        last = self._last()
        if event.get("repeat"):
            if last is not None and last.kind in ("press", "type"):
                last.add(event)
            return
        if not _is_typing(event):
            self._open(event, {"type": "press", "keys": _key_combination(event)})
            return

        key = _target_key(event)
        draft = (
            last if last is not None and last.kind == "type" and last.target_key == key else None
        )
        if draft is None:
            draft = self._open(event, {"type": "type", "text": ""})
            draft.target_key = key
            self._typing[key] = draft
        else:
            draft.add(event)
        if event.get("masked"):
            draft.action["masked"] = True
        elif event["key"] == "Backspace":
            if draft.typed:
                draft.typed.pop()
        elif len(event["key"]) == 1:
            draft.typed.append(event["key"])

    def value(self, event: dict[str, Any]) -> None:
        target = event.get("target") or {}
        if "checked" in event or "files" in event:
            # The click on the checkbox or the file button is the action.
            return
        if target.get("tag") == "SELECT":
            # Options are picked from a native popup that fires no click.
            if event["type"] == "change":
                self._open(
                    event,
                    {
                        "type": "select",
                        "value": event.get("value", ""),
                        "text": event.get("text", ""),
                    },
                )
            return

        key = _target_key(event)
        draft = self._typing.get(key)
        if draft is None or event["t"] - draft.t_end > _TYPING_RESUME_MS:
            if not event.get("masked") and not event.get("value"):
                return
            # Text that arrived without key presses: paste, autofill, a picker.
            draft = self._open(event, {"type": "type", "text": ""})
            draft.target_key = key
            self._typing[key] = draft
        else:
            draft.events.append(event)
            if draft is self._last():
                draft.t_end = max(draft.t_end, event["t"])
        if event.get("masked"):
            draft.action["masked"] = True
        elif "value" in event:
            draft.action["text"] = event["value"]
            draft.has_value = True

    # --- Scroll and navigation --------------------------------------------------------

    def scroll(self, event: dict[str, Any]) -> None:
        end = event["t"] + event.get("duration_ms", 0)
        last = self._last()
        if (
            last is not None
            and last.kind == "scroll"
            and last.target_key == _target_key(event)
            and event["t"] - last.t_end <= _SCROLL_MERGE_MS
        ):
            last.add(event)
            last.t_end = max(last.t_end, end)
            last.action["dx"] += event.get("dx", 0)
            last.action["dy"] += event.get("dy", 0)
            return
        action: dict[str, Any] = {"type": "scroll"}
        if "x" in event and not event.get("frame_local"):
            action.update(x=event["x"], y=event["y"])
        action.update(dx=event.get("dx", 0), dy=event.get("dy", 0))
        draft = self._open(event, action)
        draft.target_key = _target_key(event)
        draft.t_end = end

    def navigation(self, event: dict[str, Any]) -> None:
        if event.get("initiator") == "recorder":
            # Opening the start page sets the scene; it is not the participant's.
            return
        cause = self._last(event.get("tab"))
        if cause is not None and cause.kind in _CAUSES_NAVIGATION:
            after_action = event["t"] - cause.t_end <= _NAVIGATION_AFTER_ACTION_MS
            after_navigation = (
                cause.last_navigation_t is not None
                and event["t"] - cause.last_navigation_t <= _NAVIGATION_AFTER_NAVIGATION_MS
            )
            if after_action or after_navigation:
                if cause.kind == "navigate":
                    cause.action["url"] = event.get("url", "")
                else:
                    cause.navigated_to = event.get("url", "")
                cause.last_navigation_t = event["t"]
                cause.events.append(event)
                return
        # Address bar, back and forward buttons, bookmarks: no page event precedes these.
        draft = self._open(event, {"type": "navigate", "url": event.get("url", "")})
        draft.last_navigation_t = event["t"]


def _pointer_action(kind: str, event: dict[str, Any]) -> dict[str, Any]:
    action: dict[str, Any] = {"type": kind, "x": event.get("x"), "y": event.get("y")}
    if kind == "click" and event.get("button", "left") != "left":
        action["button"] = event["button"]
    return action


def _fold(events: list[dict[str, Any]]) -> list[_Draft]:
    assembler = _Assembler()
    handlers: dict[str, Callable[[dict[str, Any]], None]] = {
        "click": assembler.click,
        "dblclick": assembler.double_click,
        "contextmenu": assembler.context_menu,
        "key": assembler.key,
        "input": assembler.value,
        "change": assembler.value,
        "scroll": assembler.scroll,
        "navigation": assembler.navigation,
    }
    for event in sorted(events, key=lambda event: (event["t"], event["id"])):
        handler = handlers.get(event["type"])
        if handler is not None:
            handler(event)

    for draft in assembler.drafts:
        if draft.kind == "type":
            if draft.action.get("masked"):
                draft.action["text"] = None
            elif not draft.has_value:
                # Typed somewhere that reports no value, such as a canvas.
                draft.action["text"] = "".join(draft.typed)
    return assembler.drafts


def _speech_between(words: list[dict[str, Any]], start: int | None, end: int | None) -> str:
    return " ".join(
        word["text"]
        for word in words
        if (start is None or word["t"] >= start) and (end is None or word["t"] < end)
    )


def build_steps(
    events: list[dict[str, Any]],
    words: list[dict[str, Any]],
    *,
    end_t: int,
    offset_ms: int | None = None,
    has_screenshot: Callable[[str], bool] = lambda path: True,
) -> list[dict[str, Any]]:
    """Fold events into steps and give each the speech that led up to it.

    ``words`` carry session time ``t``. A step gets what was said since the step
    before it: thinking aloud precedes the action it explains. What was said
    after the last action goes to a closing ``done`` step at the session end.
    """

    def video_time(t: int) -> float | None:
        return None if offset_ms is None else round((t + offset_ms) / 1000, 3)

    steps: list[dict[str, Any]] = []
    previous_t: int | None = None
    for draft in _fold(events):
        screenshot = next(
            (
                event["screenshot"]
                for event in draft.events
                if event.get("screenshot") and has_screenshot(event["screenshot"])
            ),
            None,
        )
        step: dict[str, Any] = {
            "index": len(steps) + 1,
            "t": draft.t,
            "t_end": draft.t_end,
            "video_t": video_time(draft.t),
            "tab": draft.tab,
            "url": draft.first.get("url"),
            "viewport": draft.first.get("viewport"),
            "action": draft.action,
            "target": draft.first.get("target"),
            "screenshot": screenshot,
            "speech": _speech_between(words, previous_t, draft.t),
        }
        if draft.navigated_to is not None:
            step["navigated_to"] = draft.navigated_to
        step["events"] = [event["id"] for event in draft.events]
        steps.append(step)
        previous_t = draft.t

    end_t = max(end_t, previous_t or 0)
    steps.append(
        {
            "index": len(steps) + 1,
            "t": end_t,
            "t_end": end_t,
            "video_t": video_time(end_t),
            "tab": None,
            "url": None,
            "viewport": None,
            "action": {"type": "done"},
            "target": None,
            "screenshot": None,
            "speech": _speech_between(words, previous_t, None),
            "events": [],
        }
    )
    return steps
