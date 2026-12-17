import pytest

from jarvis.tools.base import ToolError
from jarvis.tools.voicemeeter import Voicemeeter, check_channels

from .fakes import FakeMixer

CHANNELS = {"mic": "Strip[0]", "pc_audio": "Strip[3]", "music": "Strip[4]", "speakers": "Bus[0]", "headphones": "Bus[1]"}


@pytest.fixture
def vm():
    return Voicemeeter(CHANNELS, mixer=FakeMixer())


def test_change_reads_live_value_then_adds(vm):
    vm.mixer.values["Strip[3].Gain"] = -12.0
    r = vm.set_volume("pc_audio", change_db=-3)
    assert vm.mixer.values["Strip[3].Gain"] == -15.0
    assert r.message == "PC audio at -15 dB" and not r.news


def test_level_is_exact_and_clamped(vm):
    vm.set_volume("speakers", level_db=-20)
    assert vm.mixer.values["Bus[0].Gain"] == -20
    vm.mixer.values["Strip[4].Gain"] = 10.0
    r = vm.set_volume("music", change_db=10)
    assert vm.mixer.values["Strip[4].Gain"] == 12.0
    assert r.news and "limit" in r.message


def test_needs_exactly_one_of_change_or_level(vm):
    with pytest.raises(ToolError):
        vm.set_volume("mic")
    with pytest.raises(ToolError):
        vm.set_volume("mic", change_db=1, level_db=1)


def test_mute_mic(vm):
    vm.mute("mic", True)
    assert vm.mixer.values["Strip[0].Mute"] == 1.0 and vm.is_muted("mic")
    assert vm.mute("mic", False).message == "Mic unmuted"


def test_output_switches_a1_a2_on_pc_audio_and_music(vm):
    vm.output("headphones")
    v = vm.mixer.values
    assert (v["Strip[3].A1"], v["Strip[3].A2"], v["Strip[4].A1"], v["Strip[4].A2"]) == (0.0, 1.0, 0.0, 1.0)
    vm.output("both")
    assert v["Strip[3].A1"] == v["Strip[3].A2"] == 1.0
    # The mic strip (routed to Discord on B1/B2) is never touched.
    assert not any(p.startswith("Strip[0]") for p, _ in vm.mixer.log)


def test_music_pointing_at_pc_audio_strip_is_switched_once():
    vm = Voicemeeter(dict(CHANNELS, music="Strip[3]"), mixer=FakeMixer())
    vm.output("speakers")
    assert [p for p, _ in vm.mixer.log] == ["Strip[3].A1", "Strip[3].A2"]


def test_unconfigured_target(vm):
    vm2 = Voicemeeter({"pc_audio": "Strip[3]"}, mixer=FakeMixer())
    with pytest.raises(ToolError, match="isn't set up"):
        vm2.mute("mic", True)


@pytest.mark.parametrize(
    "bad",
    [{"mic": "Strip0"}, {"speakers": "Strip[1]"}, {"subwoofer": "Bus[2]"}],
)
def test_bad_channel_config_is_caught(bad):
    with pytest.raises(ValueError):
        check_channels(bad)
