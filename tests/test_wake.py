"""Wake-word detectors, heads, clips and replay (no microphone, no downloads)."""

import numpy as np
import pytest

from jarvis import clips as clipmod
from jarvis.audio import FRAME_SAMPLES
from jarvis.config import DEFAULT_CONFIG_PATH, WakeConfig, load_config
from jarvis.replay import ClipResult, frames_of, run_clip, sweep
from jarvis.replay import format_report as report
from jarvis.wake import BARE_JARVIS_HEAD, Detection, Head, WakeWord, from_config
from jarvis.wake_train import predict, train_head

FRAME = np.zeros(FRAME_SAMPLES, dtype=np.int16)


class FakeWake(WakeWord):
    """WakeWord with scripted scores instead of the openWakeWord models."""

    def __init__(self, script, verifier=None, verifier_threshold=0.5, peak_frames=2, threshold=0.5,
                 bare_threshold=0.5, cooldown_frames=5):
        self.model_name, self.threshold, self.bare_threshold = "hey_jarvis", threshold, bare_threshold
        self.bare_head = None
        self.verifier, self.verifier_threshold = verifier, verifier_threshold
        self.peak_frames = peak_frames
        self._cooldown_frames, self._ignore, self._pending = cooldown_frames, 0, None
        self.rejected = 0
        self.on_reject = lambda *a: None
        self.script = list(script)
        self.resets = 0

    def scores(self, frame):
        return dict(self.script.pop(0))

    def features(self):
        return np.ones((16, 96), np.float32)

    class _M:
        def __init__(self, outer):
            self.outer = outer

        def reset(self):
            self.outer.resets += 1

    @property
    def _model(self):
        return FakeWake._M(self)


def feed(wake, n):
    out = []
    for _ in range(n):
        out.append(wake.detect(FRAME))
    return out


def test_reports_the_peak_not_the_first_frame_over_threshold():
    w = FakeWake([{"hey_jarvis": s} for s in (0.1, 0.55, 0.9, 0.7, 0.2)])
    d = [x for x in feed(w, 5) if x][0]
    assert d.phrase == "hey_jarvis" and d.score == 0.55 and d.peak == 0.9
    assert len(d.frames) == 2  # audio heard after the first crossing goes to the recorder


def test_decides_after_peak_frames_even_if_still_rising():
    w = FakeWake([{"hey_jarvis": s} for s in (0.6, 0.7, 0.8, 0.9)], peak_frames=2)
    d = feed(w, 3)
    assert d[:2] == [None, None] and d[2] is not None and d[2].peak == 0.8


def test_peak_frames_zero_decides_immediately():
    w = FakeWake([{"hey_jarvis": 0.7}], peak_frames=0)
    assert feed(w, 1)[0].peak == 0.7


def test_quiet_audio_never_wakes():
    w = FakeWake([{"hey_jarvis": 0.2}] * 20)
    assert not any(feed(w, 20))


def test_cooldown_ignores_detections_then_allows_again():
    w = FakeWake([{"hey_jarvis": 0.9}] * 12, cooldown_frames=3, peak_frames=0)
    w.start_cooldown()
    got = feed(w, 5)
    assert got[:3] == [None] * 3 and got[3] is not None


def test_bare_detector_has_its_own_threshold_and_main_wins_ties():
    w = FakeWake([{"hey_jarvis": 0.2, "jarvis": 0.7}, {"hey_jarvis": 0.8, "jarvis": 0.9}],
                 bare_threshold=0.6, peak_frames=0)
    assert feed(w, 1)[0].phrase == "jarvis"
    w = FakeWake([{"hey_jarvis": 0.8, "jarvis": 0.9}], bare_threshold=0.6, peak_frames=0)
    assert feed(w, 1)[0].phrase == "hey_jarvis"


class FixedVerifier:
    def __init__(self, v):
        self.v = v

    def __call__(self, features):
        return self.v


def test_voice_check_rejects_and_reports():
    seen = []
    w = FakeWake([{"hey_jarvis": 0.9}], verifier=FixedVerifier(0.2), peak_frames=0)
    w.on_reject = lambda *a: seen.append(a)
    assert feed(w, 1)[0] is None and w.rejected == 1 and seen == [("hey_jarvis", 0.9, 0.2)]


def test_voice_check_passes_and_is_reported():
    w = FakeWake([{"hey_jarvis": 0.9}], verifier=FixedVerifier(0.8), peak_frames=0)
    assert feed(w, 1)[0].verifier == 0.8


# --- heads ---------------------------------------------------------------------


def toy(n=400, seed=0):
    rng = np.random.default_rng(seed)
    X = rng.normal(0, 1, (n, 16, 96)).astype(np.float32)
    y = (rng.random(n) > 0.5).astype(int)
    X[y == 1, :, :8] += 2.0
    return X, y


def test_head_learns_and_scalar_matches_vectorised(tmp_path):
    X, y = toy()
    head = train_head(X, y, hidden=8, epochs=15)
    p = predict(head, X)
    assert ((p > 0.5) == y).mean() > 0.95
    assert head(X[0]) == pytest.approx(float(p[0]), abs=1e-5)
    head.save(tmp_path / "h.npz")
    again = Head.load(tmp_path / "h.npz")
    assert again(X[3]) == pytest.approx(head(X[3]), abs=1e-6)


def test_head_files_are_not_pickles(tmp_path):
    X, y = toy(60)
    train_head(X, y, hidden=4, epochs=1).save(tmp_path / "h.npz")
    with np.load(tmp_path / "h.npz", allow_pickle=False) as z:  # would raise if anything were pickled
        assert set(z.files) >= {"mean", "std", "W0", "b0", "W1", "b1"}


def test_bundled_bare_jarvis_head_loads_and_stays_quiet_on_silence():
    head = Head.load(BARE_JARVIS_HEAD)
    assert head(np.zeros((16, 96), np.float32)) < 0.5
    cfg = load_config(DEFAULT_CONFIG_PATH).wake
    cfg.bare_jarvis, cfg.verifier = True, False
    wake = from_config(cfg)
    assert set(wake.scores(FRAME)) == {"hey_jarvis", "jarvis"}
    assert not any(wake.detect(FRAME) for _ in range(40))


def test_wake_config_checks_its_numbers():
    with pytest.raises(ValueError, match="bare_threshold"):
        WakeConfig(bare_threshold=1.5)
    with pytest.raises(ValueError, match="peak_frames"):
        WakeConfig(peak_frames=9)


# --- clips -----------------------------------------------------------------------


def test_wav_roundtrip_and_conversion(tmp_path):
    audio = (np.sin(np.arange(16000) / 20) * 8000).astype(np.int16)
    clipmod.write_wav(tmp_path / "a.wav", audio)
    assert np.array_equal(clipmod.read_wav(tmp_path / "a.wav"), audio)
    from scipy.io import wavfile

    wavfile.write(tmp_path / "b.wav", 48000, np.repeat(audio, 3))  # 48 kHz
    assert abs(len(clipmod.read_wav(tmp_path / "b.wav")) - 16000) <= 2
    wavfile.write(tmp_path / "c.wav", 16000, np.stack([audio, audio], axis=1))  # stereo
    assert clipmod.read_wav(tmp_path / "c.wav").ndim == 1


def test_manifest_lists_clips_and_finds_unlisted_wavs(tmp_path):
    clipmod.write_wav(tmp_path / "wake" / "0001.wav", np.zeros(1600, np.int16))
    clipmod.write_wav(tmp_path / "other" / "0001.wav", np.zeros(1600, np.int16))
    clipmod.add_to_manifest(clipmod.Clip("wake/0001.wav", "wake", "hey Jarvis", "quiet"), tmp_path)
    clipmod.add_to_manifest(clipmod.Clip("wake/gone.wav", "wake", "missing file"), tmp_path)
    found = clipmod.load_manifest(tmp_path)
    assert [(c.file, c.text) for c in found] == [("wake/0001.wav", "hey Jarvis"), ("other/0001.wav", "")]
    assert clipmod.next_name(tmp_path, "wake") == "wake/0002.wav"
    assert found[0].wakes and not found[1].wakes


def test_session_plan_covers_phrases_styles_and_commands():
    plan = clipmod.session_plan(seed=1)
    kinds = [p.kind for p in plan]
    assert kinds.count("wake") == 24 and kinds.count("other") == 12 and kinds.count("commands") == 12
    wake = [p for p in plan if p.kind == "wake"]
    assert {"hey Jarvis", "Jarvis", "okay Jarvis"} <= {p.text for p in wake}
    assert {"normal", "quiet", "far"} <= {p.style for p in wake}
    assert all(p.case for p in plan if p.kind == "commands")


# --- replay ----------------------------------------------------------------------


def result(text, peaks, woke=True, kind="wake"):
    det = Detection("hey_jarvis", 0.5, 0.9) if woke else None
    return ClipResult(clipmod.Clip(f"{kind}/1.wav", kind, text), det, peaks)


def test_frames_are_whole_80ms_frames_with_silence_either_side():
    frames = frames_of(np.ones(16000, np.int16))
    assert all(len(f) == FRAME_SAMPLES for f in frames)
    assert not frames[0].any() and not frames[-1].any() and frames[14].any()


def test_sweep_counts_hey_clips_for_main_and_all_wake_clips_for_bare():
    rs = [result("hey Jarvis", {"hey_jarvis": 0.9, "jarvis": 0.8}),
          result("Jarvis", {"hey_jarvis": 0.1, "jarvis": 0.7}),
          result("hey Travis", {"hey_jarvis": 0.6, "jarvis": 0.2}, kind="other")]
    assert sweep(rs, "hey_jarvis", [0.5]) == [(0.5, 1.0, 1.0)]  # Jarvis-alone isn't expected to hit it
    assert sweep(rs, "jarvis", [0.5]) == [(0.5, 1.0, 0.0)]


def test_replay_on_silence_does_not_wake():
    cfg = load_config(DEFAULT_CONFIG_PATH)
    cfg.wake.verifier = False
    r = run_clip(from_config(cfg.wake), clipmod.Clip("wake/1.wav", "wake", "x"), np.zeros(16000, np.int16))
    assert r.detection is None and set(r.peaks) == {"hey_jarvis", "jarvis"}


def test_report_lists_misses_and_false_wakes():
    cfg = load_config(DEFAULT_CONFIG_PATH)
    rs = [result("hey Jarvis", {"hey_jarvis": 0.9}), result("Jarvis", {"hey_jarvis": 0.0, "jarvis": 0.1}, woke=False),
          result("hey Travis", {"hey_jarvis": 0.7}, kind="other")]
    text = report(rs, cfg)
    assert "woke on 1/2 wake clips" in text and "woke on 1/1 clips that should NOT" in text
    assert "Missed" in text and "Woke when it shouldn't" in text and "threshold sweep" in text
    assert "No clips found" in report([], cfg)


def test_training_the_voice_check_needs_enough_clips(tmp_path, monkeypatch, capsys):
    from jarvis import wake_tools

    monkeypatch.setattr(clipmod, "CLIPS_DIR", tmp_path)
    cfg = load_config(DEFAULT_CONFIG_PATH)
    assert wake_tools.train_verifier(cfg) == 1
    assert "at least" in capsys.readouterr().out
    assert wake_tools.run_bench(cfg) == 1


def test_a_rejected_wake_is_not_reported_again_for_the_same_phrase():
    seen = []
    w = FakeWake([{"hey_jarvis": 0.9}] * 6, verifier=FixedVerifier(0.1), peak_frames=0)
    w.on_reject = lambda *a: seen.append(a)
    feed(w, 6)
    assert len(seen) == 1


def test_damaged_voice_check_is_ignored(tmp_path, monkeypatch):
    from jarvis import wake

    bad = tmp_path / "verifier.npz"
    np.savez(bad, mean=np.zeros(3), std=np.ones(3), W0=np.zeros((3, 2)), b0=np.zeros(2), W1=np.zeros((2, 1)),
             b1=np.zeros(1))
    monkeypatch.setattr(wake, "VERIFIER_PATH", bad)
    cfg = load_config(DEFAULT_CONFIG_PATH).wake
    cfg.verifier = True
    assert wake.from_config(cfg).verifier is None


def test_tune_wake_uses_only_the_main_detector_and_counts_rejections():
    from jarvis.tune import advise_wake

    real = [{"wake_score": 0.9, "route": "fast", "tools": [{"tool": "media"}], "wake_phrase": "hey_jarvis"}] * 6
    bare = [{"wake_score": 0.65, "route": "fast", "tools": [{"tool": "media"}], "wake_phrase": "jarvis"}] * 6
    old = [{"wake_score": 0.8, "route": "fast", "tools": [{"tool": "media"}]}]
    rejected = [{"wake_score": 0.4, "outcome": "wake_rejected", "wake_phrase": "hey_jarvis"}] * 2
    a = advise_wake(real + bare + old + rejected, 0.35)
    assert len(a.real) == 7 and a.false == [0.4, 0.4]
