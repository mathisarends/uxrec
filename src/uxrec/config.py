"""Recorder configuration: defaults, then ``uxrec.toml``, then command-line flags."""

from __future__ import annotations

import tomllib
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Literal

CONFIG_FILE = "uxrec.toml"

WindowMode = Literal["maximized", "fullscreen", "kiosk"]
ScreenshotFormat = Literal["png", "jpeg", "webp"]
GrabberChoice = Literal["auto", "ddagrab", "gdigrab"]


class ConfigError(Exception):
    """The configuration is incomplete or contradictory."""


@dataclass(slots=True)
class Config:
    """Everything one recording needs. Stored in ``session.json`` for the recorder process."""

    # Study and participant
    pseudonym: str = ""
    consent_ref: str = ""
    study: str | None = None
    scenario: str | None = None
    tasks: list[str] = field(default_factory=list)
    retention_days: int | None = None

    # Chrome
    start_url: str | None = None
    chrome: str | None = None
    window: WindowMode = "maximized"
    headless: bool = False

    # Capture
    capture: bool = True
    ffmpeg: str = "ffmpeg"
    fps: int = 30
    display: str = "primary"  # primary, all, or the Windows device name, e.g. DISPLAY2
    studio_display: str | None = None  # assigned at session start by the presenter view
    grabber: GrabberChoice = "auto"
    video_height: int = 1080
    audio: bool = True
    mic: str | None = None
    webcam: str | None = None
    max_duration_s: int = 4 * 60 * 60

    # Browser recording
    pointer_hz: float = 0.0
    screenshots: bool = True
    screenshot_format: ScreenshotFormat = "png"
    network: bool = True
    sync_marker: bool = True

    def validate(self) -> None:
        """Recording is unobtrusive, never covert: it needs documented consent."""
        if not self.pseudonym:
            raise ConfigError("a participant pseudonym is required (--pseudonym)")
        if not self.consent_ref:
            raise ConfigError(
                "recording starts only after documented consent: "
                "pass the reference of the signed form (--consent)"
            )
        if self.retention_days is None or self.retention_days < 1:
            raise ConfigError(
                "each study sets a retention period: set retention_days in "
                f"{CONFIG_FILE} or pass --retention-days"
            )
        if self.fps < 1:
            raise ConfigError("fps must be at least 1")
        if self.pointer_hz < 0:
            raise ConfigError("pointer_hz must not be negative")

    def consent_data_types(self) -> list[str]:
        """The data types this recording captures; the consent form names each one."""
        types = []
        if self.capture:
            types.append("screen")
            if self.audio:
                types.append("audio")
            if self.webcam:
                types.append("webcam")
        types.append("keystrokes")
        if self.network:
            types.append("network")
        return types

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Config:
        known = {item.name for item in fields(cls)}
        unknown = sorted(set(data) - known)
        if unknown:
            raise ConfigError(f"unknown configuration keys: {', '.join(unknown)}")
        return cls(**data)


_SECTIONS: dict[str, tuple[str, ...]] = {
    "study": ("study", "scenario", "tasks", "retention_days", "start_url"),
    "chrome": ("chrome", "window", "headless"),
    "capture": (
        "capture",
        "ffmpeg",
        "fps",
        "display",
        "grabber",
        "video_height",
        "audio",
        "mic",
        "webcam",
        "max_duration_s",
    ),
    "browser": ("pointer_hz", "screenshots", "screenshot_format", "network", "sync_marker"),
}

_RENAMED = {
    ("study", "name"): "study",
    ("chrome", "path"): "chrome",
    ("capture", "enabled"): "capture",
}


def load_config_file(path: Path) -> dict[str, Any]:
    """Read ``uxrec.toml`` into flat :class:`Config` field values.

    ```toml
    [study]
    name = "checkout-2026"
    scenario = "guest-checkout"
    tasks = ["find-product", "pay"]
    retention_days = 90
    start_url = "https://app.example/"

    [capture]
    mic = "Microphone (USB Audio)"
    ```
    """
    with path.open("rb") as file:
        document = tomllib.load(file)

    values: dict[str, Any] = {}
    for section, content in document.items():
        if section not in _SECTIONS or not isinstance(content, dict):
            raise ConfigError(f"{path}: unknown section [{section}]")
        for key, value in content.items():
            name = _RENAMED.get((section, key), key)
            if name not in _SECTIONS[section]:
                raise ConfigError(f"{path}: unknown key {key!r} in [{section}]")
            values[name] = value
    return values


def build_config(
    overrides: dict[str, Any],
    config_path: Path | None = None,
    *,
    search_dir: Path | None = None,
) -> Config:
    """Layer command-line overrides (``None`` means "not given") over the config file."""
    values: dict[str, Any] = {}
    if config_path is None:
        default = (search_dir or Path.cwd()) / CONFIG_FILE
        config_path = default if default.is_file() else None
    elif not config_path.is_file():
        raise ConfigError(f"config file not found: {config_path}")
    if config_path is not None:
        values.update(load_config_file(config_path))

    values.update({key: value for key, value in overrides.items() if value is not None})
    try:
        return Config.from_dict(values)
    except TypeError as error:
        raise ConfigError(str(error)) from error
