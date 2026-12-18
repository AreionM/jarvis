import hashlib
import io
import tarfile

import pytest

from jarvis import stt
from jarvis.config import SttConfig


def test_clean_text_drops_unknown_marks():
    assert stt.clean_text("Open Notepad<unk>") == "Open Notepad"
    assert stt.clean_text("  play <unk> music ") == "play music"


def test_engine_must_be_known():
    with pytest.raises(ValueError, match="parakeet or whisper"):
        SttConfig(engine="vosk")


def test_falls_back_to_whisper_when_parakeet_missing(monkeypatch, tmp_path):
    made = []
    monkeypatch.setattr(stt, "PARAKEET_DIR", tmp_path / "none")
    monkeypatch.setattr(stt, "parakeet_ready", lambda folder=None: False)
    monkeypatch.setattr(stt, "WhisperTranscriber", lambda cfg: made.append(cfg) or "whisper")
    said = []
    assert stt.load_transcriber(SttConfig(engine="parakeet"), out=said.append) == "whisper"
    assert made and "stt download" in said[0]


def test_whisper_when_asked(monkeypatch):
    monkeypatch.setattr(stt, "parakeet_ready", lambda folder=None: True)
    monkeypatch.setattr(stt, "WhisperTranscriber", lambda cfg: "whisper")
    monkeypatch.setattr(stt, "ParakeetTranscriber", lambda cfg: "parakeet")
    assert stt.load_transcriber(SttConfig(engine="whisper")) == "whisper"
    assert stt.load_transcriber(SttConfig(engine="parakeet")) == "parakeet"


def _archive() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as tar:
        for name in (*stt.PARAKEET_FILES, "README.md", "test_wavs/0.wav"):
            data = f"fake {name}".encode()
            info = tarfile.TarInfo(f"{stt.PARAKEET_NAME}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class FakeStream:
    def __init__(self, data):
        self.data = data
        self.headers = {"content-length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def raise_for_status(self):
        pass

    def iter_bytes(self, n):
        for i in range(0, len(self.data), 1000):
            yield self.data[i:i + 1000]


def test_download_checks_and_unpacks_only_the_model(monkeypatch, tmp_path):
    import httpx

    data = _archive()
    monkeypatch.setattr(httpx, "stream", lambda *a, **kw: FakeStream(data))
    target = stt.download_parakeet(tmp_path, out=lambda m: None, sha256=hashlib.sha256(data).hexdigest())
    assert sorted(p.name for p in target.iterdir()) == sorted(stt.PARAKEET_FILES)
    assert not list(tmp_path.glob("*.part"))


def test_download_refuses_a_bad_checksum(monkeypatch, tmp_path):
    import httpx

    monkeypatch.setattr(httpx, "stream", lambda *a, **kw: FakeStream(_archive()))
    with pytest.raises(RuntimeError, match="checksum"):
        stt.download_parakeet(tmp_path, out=lambda m: None, sha256="0" * 64)
    assert not (tmp_path / stt.PARAKEET_NAME).exists()
    assert not list(tmp_path.glob("*.part"))


def test_broken_parakeet_falls_back_to_whisper(monkeypatch):
    def boom(cfg):
        raise RuntimeError("bad model")

    monkeypatch.setattr(stt, "parakeet_ready", lambda folder=None: True)
    monkeypatch.setattr(stt, "ParakeetTranscriber", boom)
    monkeypatch.setattr(stt, "WhisperTranscriber", lambda cfg: "whisper")
    said = []
    assert stt.load_transcriber(SttConfig(), out=said.append) == "whisper" and "didn't load" in said[0]


def test_failed_unpack_leaves_no_complete_looking_folder(monkeypatch, tmp_path):
    import httpx

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as tar:  # one model file missing
        for name in stt.PARAKEET_FILES[:2]:
            info = tarfile.TarInfo(f"{stt.PARAKEET_NAME}/{name}")
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))
    data = buf.getvalue()
    monkeypatch.setattr(httpx, "stream", lambda *a, **kw: FakeStream(data))
    with pytest.raises(RuntimeError, match="expected model files"):
        stt.download_parakeet(tmp_path, out=lambda m: None, sha256=hashlib.sha256(data).hexdigest())
    assert list(tmp_path.iterdir()) == []
