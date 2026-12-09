import pytest

from uxrec.config import Config, ConfigError, build_config


def valid(**overrides):
    return Config(**{"pseudonym": "P07", "consent_ref": "CF-12", "retention_days": 90} | overrides)


def test_recording_needs_documented_consent():
    with pytest.raises(ConfigError, match="consent"):
        valid(consent_ref="").validate()


def test_recording_needs_a_retention_period():
    with pytest.raises(ConfigError, match="retention"):
        valid(retention_days=None).validate()


def test_consent_data_types_follow_what_is_captured():
    assert valid().consent_data_types() == ["screen", "audio", "keystrokes", "network"]
    assert valid(webcam="Camera", audio=False, network=False).consent_data_types() == [
        "screen",
        "webcam",
        "keystrokes",
    ]


def test_flags_override_the_config_file(tmp_path):
    (tmp_path / "uxrec.toml").write_text(
        """
        [study]
        name = "checkout-2026"
        tasks = ["find-product", "pay"]
        retention_days = 90
        start_url = "https://app.example/"

        [capture]
        fps = 25
        mic = "Microphone (USB Audio)"
        """,
        encoding="utf-8",
    )

    config = build_config(
        {"pseudonym": "P07", "consent_ref": "CF-12", "fps": 30, "mic": None},
        search_dir=tmp_path,
    )

    assert config.study == "checkout-2026"
    assert config.tasks == ["find-product", "pay"]
    assert config.retention_days == 90
    assert config.fps == 30
    assert config.mic == "Microphone (USB Audio)"
    config.validate()


def test_unknown_config_keys_are_rejected(tmp_path):
    path = tmp_path / "uxrec.toml"
    path.write_text("[capture]\nframerate = 30\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="framerate"):
        build_config({}, path)


def test_config_round_trips_through_session_json():
    config = valid(tasks=["pay"], pointer_hz=20.0)

    assert Config.from_dict(config.to_dict()) == config
