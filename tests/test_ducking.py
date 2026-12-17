import pytest

from jarvis.config import DEFAULT_CONFIG_PATH, DuckingConfig, load_config
from jarvis.ducking import Ducker
from jarvis.tools.voicemeeter import Voicemeeter

from .fakes import FakeMixer


@pytest.fixture
def setup(tmp_path):
    cfg = load_config(DEFAULT_CONFIG_PATH)
    mixer = FakeMixer()
    mixer.set("Strip[3].Gain", -5.0)
    vm = Voicemeeter(cfg.voicemeeter, mixer=mixer)
    state = tmp_path / "duck.json"
    return Ducker(DuckingConfig(), vm, state), mixer, state


def gain(mixer):
    return mixer.get("Strip[3].Gain")


def test_duck_and_restore(setup):
    d, mixer, state = setup
    d.duck()
    assert gain(mixer) == -17.0 and state.exists()
    d.restore()
    assert gain(mixer) == -5.0 and not state.exists() and not d.active


def test_reply_depth_is_measured_from_the_original(setup):
    d, mixer, _ = setup
    d.duck()
    d.duck(6)
    assert gain(mixer) == -11.0
    d.restore()
    assert gain(mixer) == -5.0


def test_your_own_change_while_ducked_wins(setup):
    d, mixer, _ = setup
    d.duck()
    mixer.set("Strip[3].Gain", -2.0)  # you turned it up yourself
    d.duck(6)
    d.restore()
    assert gain(mixer) == -2.0


def test_disabled_does_nothing(setup):
    d, mixer, state = setup
    d.cfg = DuckingConfig(enabled=False)
    d.duck()
    d.restore()
    assert gain(mixer) == -5.0 and not state.exists()


def test_never_below_the_floor(setup):
    d, mixer, _ = setup
    mixer.set("Strip[3].Gain", -55.0)
    d.duck()
    assert gain(mixer) == -60.0


def test_voicemeeter_closed_is_harmless(tmp_path):
    class Broken:
        def get(self, p):
            raise RuntimeError("closed")

        def set(self, p, v):
            raise RuntimeError("closed")

    cfg = load_config(DEFAULT_CONFIG_PATH)
    d = Ducker(DuckingConfig(), Voicemeeter(cfg.voicemeeter, mixer=Broken()), tmp_path / "d.json")
    d.duck()
    d.restore()
    assert not d.active


def test_recover_after_a_crash(setup):
    d, mixer, state = setup
    d.duck()
    crashed = Ducker(DuckingConfig(), d.vm, state)  # a new process: nothing remembered
    crashed.recover()
    assert gain(mixer) == -5.0 and not state.exists()


def test_negative_depth_rejected():
    with pytest.raises(ValueError):
        DuckingConfig(db=-3)
