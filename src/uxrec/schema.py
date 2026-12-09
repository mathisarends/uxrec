"""The record shapes uxrec writes.

These are the one definition of the session format in this repository. The
on-site recorder is its first producer; a remote producer (browser extension)
writes the same records. ``Step`` is meant to be shared with the agent platform
and scrubline once the shared schema has a home; until then it lives here.

All ``t`` values are milliseconds since session start. Coordinates are CSS
pixels in the top-level viewport, the space a coordinate-based agent acts in.
"""

from __future__ import annotations

from typing import Any, Literal, NotRequired, TypedDict

EventType = Literal[
    "click",
    "dblclick",
    "contextmenu",
    "scroll",
    "key",
    "input",
    "change",
    "submit",
    "focus",
    "pointer",
    "resize",
    "navigation",
    "tab_open",
    "tab_close",
    "sync_marker",
]


class Viewport(TypedDict):
    w: int
    h: int
    dpr: NotRequired[float]


class TargetHint(TypedDict, total=False):
    """A hint for analysis only; comparison with agents relies on coordinates."""

    ref: str
    tag: str
    text: str
    id: str
    name: str
    role: str
    type: str
    href: str
    label: str
    masked: bool


class Event(TypedDict):
    """One line of ``events.jsonl``."""

    id: int
    t: int
    type: EventType
    tab: str
    url: NotRequired[str]
    viewport: NotRequired[Viewport]
    target: NotRequired[TargetHint]
    screenshot: NotRequired[str]

    # Pointer events
    x: NotRequired[float]
    y: NotRequired[float]
    button: NotRequired[str]
    frame_url: NotRequired[str]
    frame_local: NotRequired[bool]

    # Scroll
    dx: NotRequired[float]
    dy: NotRequired[float]
    scroll_x: NotRequired[float]
    scroll_y: NotRequired[float]
    duration_ms: NotRequired[int]

    # Keys and values
    key: NotRequired[str]
    code: NotRequired[str]
    modifiers: NotRequired[list[str]]
    repeat: NotRequired[bool]
    value: NotRequired[str]
    checked: NotRequired[bool]
    masked: NotRequired[bool]

    # Navigation and tabs
    same_document: NotRequired[bool]
    initiator: NotRequired[str]
    opener: NotRequired[str]


class NetworkRecord(TypedDict):
    """One line of ``network.jsonl``: metadata only, never headers or bodies."""

    id: int
    t: int
    tab: str
    method: str
    url: str
    resource_type: NotRequired[str]
    initiator: NotRequired[str]
    status: NotRequired[int]
    mime: NotRequired[str]
    protocol: NotRequired[str]
    from_cache: NotRequired[bool]
    redirected_to: NotRequired[str]
    t_response: NotRequired[int]
    t_end: NotRequired[int]
    duration_ms: NotRequired[int]
    encoded_bytes: NotRequired[int]
    error: NotRequired[str]
    incomplete: NotRequired[bool]


class Action(TypedDict, total=False):
    type: Literal[
        "click",
        "double_click",
        "right_click",
        "type",
        "press",
        "select",
        "scroll",
        "navigate",
        "done",
    ]
    x: float
    y: float
    button: str
    text: str | None
    masked: bool
    keys: str
    value: str
    dx: float
    dy: float
    url: str


class Step(TypedDict):
    """One line of ``steps.jsonl``: action + screenshot + speech slice."""

    index: int
    t: int
    t_end: int
    video_t: float | None
    tab: str | None
    url: str | None
    viewport: Viewport | None
    action: Action
    target: TargetHint | None
    screenshot: str | None
    speech: str
    navigated_to: NotRequired[str]
    events: list[int]


JsonObject = dict[str, Any]
