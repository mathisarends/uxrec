"""Render studio messages in the requesting interviewer's language."""

from __future__ import annotations

import json
from functools import cache
from importlib import resources
from typing import Any


@cache
def catalog(language: str) -> dict[str, str]:
    path = resources.files("uxrec.ui").joinpath("static", "locales", f"{language}.json")
    return json.loads(path.read_text(encoding="utf-8"))


class Message(str):
    """Keep the original API string while allowing cached jobs and checks to be translated."""

    key: str
    values: dict[str, Any]

    def __new__(cls, key: str, *, default_lang: str = "en", **values: Any) -> Message:
        message = super().__new__(cls, catalog(default_lang)[key].format_map(values))
        message.key = key
        message.values = values
        return message

    def render(self, language: str) -> str:
        values = {name: localized(value, language) for name, value in self.values.items()}
        return catalog(language)[self.key].format_map(values)


def localized(value: Any, language: str) -> Any:
    if isinstance(value, Message):
        return value.render(language)
    if isinstance(value, dict):
        return {key: localized(item, language) for key, item in value.items()}
    if isinstance(value, list):
        return [localized(item, language) for item in value]
    return value
