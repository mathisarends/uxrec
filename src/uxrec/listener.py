"""The page listener and how the on-site recorder names its injection points.

The listener itself (``listener.js``) is independent of how it is injected, so a
second producer can reuse it unchanged.
"""

from __future__ import annotations

import json
from functools import cache
from importlib import resources

WORLD_NAME = "uxrec"
"""Isolated world the listener runs in: page scripts can neither see nor call it."""

BINDING_NAME = "__uxrecEmit"
"""Function the listener hands its payloads to."""

MASK_ATTRIBUTE = "data-uxrec-mask"


@cache
def _listener_js() -> str:
    return resources.files("uxrec").joinpath("listener.js").read_text(encoding="utf-8")


def listener_source(*, pointer_hz: float = 0.0, emit: str = BINDING_NAME) -> str:
    """The listener with its options, ready to evaluate in a new document."""
    config = {"emit": emit, "maskAttribute": MASK_ATTRIBUTE, "pointerHz": pointer_hz}
    return f"globalThis.__uxrecConfig = {json.dumps(config)};\n{_listener_js()}"
