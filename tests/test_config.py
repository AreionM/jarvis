import json

import pytest

from jarvis.commandlog import CommandLog
from jarvis.config import DEFAULT_CONFIG_PATH, load_config


def test_repo_config_loads():
    cfg = load_config(DEFAULT_CONFIG_PATH)
    assert cfg.audio.input_device == "fifine"
    assert cfg.replies.mode == "smart"
    assert cfg.voicemeeter["speakers"] == "Bus[0]"
    assert cfg.voicemeeter["headphones"] == "Bus[1]"
    assert cfg.stt.cpu_threads == 4


def test_typo_in_setting_is_caught(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("[wake]\nthreshhold = 0.6\n")
    with pytest.raises(ValueError, match="threshhold"):
        load_config(p)


def test_bad_reply_mode_is_caught(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[replies]\nmode = "chatty"\n')
    with pytest.raises(ValueError, match="chatty"):
        load_config(p)


def test_command_log_appends_json_lines(tmp_path):
    log = CommandLog(tmp_path / "commands.jsonl")
    log.write(text="skip this", outcome="transcribed_only")
    log.write(outcome="no_speech")
    lines = (tmp_path / "commands.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["outcome"] for line in lines] == ["transcribed_only", "no_speech"]
    assert "ts" in json.loads(lines[0])


def test_unknown_section_is_caught(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("[spotfy]\n")
    with pytest.raises(ValueError, match="spotfy"):
        load_config(p)


def test_bad_voicemeeter_channel_is_caught_at_load(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[voicemeeter]\nmic = "Strip 0"\n')
    with pytest.raises(ValueError, match="Strip"):
        load_config(p)
