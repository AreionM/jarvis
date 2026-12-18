import logging
import threading

import pytest

from jarvis.config import DEFAULT_CONFIG_PATH, DuckingConfig, load_config
from jarvis.ducking import Ducker
from jarvis.mixerworker import MixerWorker
from jarvis.tools.base import ToolError
from jarvis.tools.voicemeeter import RemoteMixer, RunningCheck, Voicemeeter

from .fakes import FakeMixer


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_running_check_is_cached_then_expires():
    clock, calls = Clock(), []
    check = RunningCheck(scan=lambda: calls.append(1) or True, ttl=5.0, clock=clock)
    assert check() and check() and check()
    assert len(calls) == 1
    clock.t += 5.1
    assert check()
    assert len(calls) == 2


def test_running_check_invalidate_and_scan_errors():
    calls = []
    check = RunningCheck(scan=lambda: calls.append(1) or True, clock=Clock())
    check()
    check.invalidate()
    check()
    assert len(calls) == 2

    def boom():
        raise OSError("no")

    assert RunningCheck(scan=boom)() is False


class FakeVM:
    """Stands in for voicemeeterlib.api: counts logins, can be made to fail."""

    instances: list = []

    def __init__(self):
        self.values = {"Strip[0].Gain": -3.0}
        self.logged_in = False
        self.fail = False
        FakeVM.instances.append(self)

    def login(self):
        self.logged_in = True

    def logout(self):
        self.logged_in = False

    def get(self, p):
        if self.fail:
            raise RuntimeError("gone")
        return self.values.get(p, 0.0)

    def set(self, p, v):
        if self.fail:
            raise RuntimeError("gone")
        self.values[p] = v


@pytest.fixture
def remote(monkeypatch):
    import sys
    import types

    FakeVM.instances = []
    monkeypatch.setitem(sys.modules, "voicemeeterlib", types.SimpleNamespace(api=lambda kind: FakeVM()))
    scans = []
    state = {"running": True}
    check = RunningCheck(scan=lambda: scans.append(1) or state["running"], clock=Clock())
    monkeypatch.setattr("jarvis.tools.voicemeeter._running", check)
    return RemoteMixer(running=lambda: check()), scans, state


def test_connection_stays_open_and_check_is_not_repeated(remote):
    mixer, scans, _ = remote
    for _ in range(20):
        mixer.get("Strip[0].Gain")
        mixer.set("Strip[0].Gain", -4.0)
    assert len(FakeVM.instances) == 1 and len(scans) == 1


def test_reconnects_after_a_failed_call(remote):
    mixer, scans, _ = remote
    mixer.get("Strip[0].Gain")
    FakeVM.instances[0].fail = True
    assert mixer.get("Strip[0].Gain") == -3.0  # retried on a fresh connection
    assert len(FakeVM.instances) == 2 and len(scans) == 2  # rechecked at once


def test_closed_voicemeeter_reports_it_after_failure(remote):
    mixer, _, state = remote
    mixer.get("Strip[0].Gain")
    FakeVM.instances[0].fail = True
    state["running"] = False
    with pytest.raises(ToolError, match="isn't running"):
        mixer.get("Strip[0].Gain")


def test_persistent_failure_is_a_tool_error(remote):
    mixer, _, _ = remote
    mixer.get("Strip[0].Gain")
    real = FakeVM.login
    FakeVM.login = lambda self: setattr(self, "fail", True) or real(self)
    FakeVM.instances[0].fail = True
    try:
        with pytest.raises(ToolError, match="didn't answer"):
            mixer.get("Strip[0].Gain")
    finally:
        FakeVM.login = real


@pytest.fixture
def rig(tmp_path):
    cfg = load_config(DEFAULT_CONFIG_PATH)
    mixer = FakeMixer()
    mixer.set("Strip[3].Gain", -5.0)
    vm = Voicemeeter(cfg.voicemeeter, mixer=mixer)
    ducker = Ducker(DuckingConfig(), vm, tmp_path / "duck.json")
    worker = MixerWorker(vm, ducker)
    yield worker, mixer, ducker
    worker.close()


def test_mute_and_unmute_log_timing(rig, caplog):
    worker, mixer, _ = rig
    with caplog.at_level(logging.INFO, logger="jarvis.mixerworker"):
        worker.mute_mic(True)
        assert worker.flush(2)
        assert mixer.get("Strip[0].Mute") == 1.0
        worker.mute_mic(False)
        assert worker.flush(2)
    assert mixer.get("Strip[0].Mute") == 0.0
    texts = [r.getMessage() for r in caplog.records]
    assert any(t.startswith("Mic muted in ") and t.endswith(" ms") for t in texts)
    assert any(t.startswith("Mic unmuted in ") for t in texts)


def test_duck_then_restore_is_exact(rig, caplog):
    worker, mixer, ducker = rig
    with caplog.at_level(logging.INFO, logger="jarvis.mixerworker"):
        worker.duck()
        worker.restore()
        worker.mute_mic(False)
        assert worker.flush(2)
    assert mixer.get("Strip[3].Gain") == -5.0 and not ducker.active


def test_duck_applies_and_restore_returns(rig):
    worker, mixer, ducker = rig
    worker.duck()
    assert worker.flush(2)
    assert mixer.get("Strip[3].Gain") == -17.0
    worker.restore()
    assert worker.flush(2)
    assert mixer.get("Strip[3].Gain") == -5.0


def test_requests_run_in_order_and_coalesce(rig):
    worker, mixer, _ = rig
    gate = threading.Event()
    real = worker.vm.mixer.set

    started = threading.Event()

    def slow_set(p, v):
        started.set()
        gate.wait(2)
        real(p, v)

    worker.vm.mixer.set = slow_set  # type: ignore[method-assign]
    worker.mute_mic(True)  # starts, then blocks on the gate
    assert started.wait(2)
    for on in (False, True, False, True):
        worker.mute_mic(on)
    worker.duck()
    worker.duck(6)
    worker.restore()
    gate.set()
    assert worker.flush(2)
    mutes = [v for p, v in mixer.log if p == "Strip[0].Mute"]
    assert mutes == [1.0]  # the first; the last queued (also "on") had nothing left to do
    assert mixer.get("Strip[3].Gain") == -5.0  # queued ducks were cancelled by restore
    assert not any(p == "Strip[3].Gain" and v != -5.0 for p, v in mixer.log[1:])


def test_never_raises_and_logs_a_warning(tmp_path, caplog):
    class Broken:
        def get(self, p):
            raise RuntimeError("closed")

        def set(self, p, v):
            raise RuntimeError("closed")

    cfg = load_config(DEFAULT_CONFIG_PATH)
    vm = Voicemeeter(cfg.voicemeeter, mixer=Broken())
    worker = MixerWorker(vm, Ducker(DuckingConfig(), vm, tmp_path / "d.json"))
    with caplog.at_level(logging.INFO, logger="jarvis"):
        worker.mute_mic(True)
        worker.duck()
        worker.restore()
        assert worker.flush(2)
        worker.mute_mic(False)  # still alive afterwards
        assert worker.flush(2)
    assert any(r.levelno == logging.WARNING and "mic" in r.getMessage() for r in caplog.records)
    worker.close()


def test_recover_after_crash(tmp_path):
    cfg = load_config(DEFAULT_CONFIG_PATH)
    mixer = FakeMixer()
    mixer.set("Strip[3].Gain", -5.0)
    vm = Voicemeeter(cfg.voicemeeter, mixer=mixer)
    state = tmp_path / "duck.json"
    Ducker(DuckingConfig(), vm, state).duck()
    worker = MixerWorker(vm, Ducker(DuckingConfig(), vm, state))
    worker.recover()
    assert worker.flush(2)
    assert mixer.get("Strip[3].Gain") == -5.0 and not state.exists()
    worker.close()


def test_mic_you_muted_stays_muted(rig):
    worker, mixer, _ = rig
    mixer.set("Strip[0].Mute", 1.0)  # you muted it before the wake word
    worker.mute_mic(True)
    worker.mute_mic(False)
    assert worker.flush(2)
    assert mixer.get("Strip[0].Mute") == 1.0


def test_unmute_without_mute_does_nothing(rig):
    worker, mixer, _ = rig
    worker.mute_mic(False)
    assert worker.flush(2)
    assert not any(p == "Strip[0].Mute" for p, _ in mixer.log)


def test_closed_worker_ignores_requests(rig):
    worker, mixer, _ = rig
    worker.close()
    worker.mute_mic(True)
    assert mixer.get("Strip[0].Mute") == 0.0


def test_warm_reads_without_changing_anything(rig):
    worker, mixer, _ = rig
    before = list(mixer.log)
    worker.warm()
    assert worker.flush(2)
    assert mixer.log == before


def test_warm_never_raises(tmp_path):
    class Broken:
        def get(self, p):
            raise RuntimeError("closed")

        def set(self, p, v):
            raise RuntimeError("closed")

    cfg = load_config(DEFAULT_CONFIG_PATH)
    vm = Voicemeeter(cfg.voicemeeter, mixer=Broken())
    worker = MixerWorker(vm, Ducker(DuckingConfig(), vm, tmp_path / "d.json"))
    worker.warm()
    assert worker.flush(2)
    worker.close()
