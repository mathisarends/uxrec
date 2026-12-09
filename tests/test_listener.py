import json

from uxrec.listener import BINDING_NAME, MASK_ATTRIBUTE, listener_source


def test_listener_source_carries_its_options():
    source = listener_source(pointer_hz=20)
    first_line, rest = source.split("\n", 1)

    assert first_line.startswith("globalThis.__uxrecConfig = ")
    config = json.loads(first_line.removeprefix("globalThis.__uxrecConfig = ").removesuffix(";"))
    assert config == {"emit": BINDING_NAME, "maskAttribute": MASK_ATTRIBUTE, "pointerHz": 20}
    assert "addEventListener" in rest


def test_listener_does_not_depend_on_how_it_is_injected():
    source = listener_source(emit="__extensionBridge")

    # No CDP, no extension API: the sink is whatever function the config names.
    assert '"emit": "__extensionBridge"' in source
    assert "chrome." not in source
