"""The installer bundle: allowlist, privacy check, the friend's starting config."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from jarvis.config import load_config

ROOT = Path(__file__).resolve().parent.parent
PACKAGING = ROOT / "packaging"


def _load_builder():
    spec = importlib.util.spec_from_file_location("build_bundle", PACKAGING / "build_bundle.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["build_bundle"] = mod
    spec.loader.exec_module(mod)
    return mod


bb = _load_builder()


def test_friend_config_loads_and_starts_neutral() -> None:
    cfg = load_config(PACKAGING / "config.template.toml")
    assert cfg.audio.input_device in ("", None)  # the Windows default mic until setup picks one
    assert cfg.user.name == ""
    assert not cfg.ducking.enabled and not cfg.discord.mute_mic_while_listening  # need Voicemeeter
    assert not cfg.discord.enabled
    assert cfg.replies.engine == "piper"  # free, offline, no account
    assert cfg.games.get("aliases", {}) == {}
    assert cfg.spotify.get("playlists", {}) == {}
    assert "path" not in cfg.steam


def test_terms_from_config_pick_personal_values(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[audio]\ninput_device = "MyMic USB"\n'
        "[apps]\n"
        "steam = '\"Q:\\Games\\Steam\\Steam.exe\"'\n"
        "spotify = '\"%APPDATA%\\Spotify\\Spotify.exe\"'\n"
        'tool = { open = "E:\\\\Tools\\\\thing.exe --flag", also = ["x"] }\n'
        "[spotify.playlists]\n"
        '"mine" = "https://open.spotify.com/playlist/37i9dQZEVXcABCDEFGHIJK?si=zz"\n'
        '"short" = "abc"\n',
        encoding="utf-8",
    )
    terms = bb.terms_from_config(cfg)
    assert "MyMic USB" in terms
    assert "Q:\\Games\\Steam\\Steam.exe" in terms
    assert "E:\\Tools\\thing.exe" in terms
    assert "37i9dQZEVXcABCDEFGHIJK" in terms
    assert not any("%APPDATA%" in t for t in terms)  # not personal: the same on every PC
    assert "abc" not in terms


def _write(base: Path, rel: str, data: str | bytes) -> None:
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        p.write_bytes(data)
    else:
        p.write_text(data, encoding="utf-8")


def test_privacy_check_catches_personal_files_and_words(tmp_path: Path) -> None:
    _write(tmp_path, "jarvis/ok.py", "print('hello')\n")
    _write(tmp_path, "jarvis/wake_data/jarvis_bare_v1.npz", b"\x00\x01")
    _write(tmp_path, "clips/wake/take1.txt", "x")
    _write(tmp_path, "models/wake/personal.npz", b"\x00")
    _write(tmp_path, "jarvis/sample.wav", b"RIFF")
    _write(tmp_path, "logs.jsonl", "{}")
    _write(tmp_path, "jarvis/mystery.dat", b"\x00")
    _write(tmp_path, "jarvis/talk.py", "# made for Sam on his MyMic USB\n")
    _write(tmp_path, "jarvis/bad.txt", b"\xff\xfe\x00")
    found = {p.path: p.why for p in bb.privacy_problems(tmp_path, ["mymic usb"])}
    assert "jarvis/ok.py" not in found
    assert "jarvis/wake_data/jarvis_bare_v1.npz" not in found
    assert set(found) == {"clips/wake/take1.txt", "models/wake/personal.npz", "jarvis/sample.wav",
                          "logs.jsonl", "jarvis/mystery.dat", "jarvis/talk.py", "jarvis/bad.txt"}
    assert "personal word (my*******)" in found["jarvis/talk.py"]  # never prints the whole word


def test_real_bundle_passes_the_privacy_check(tmp_path: Path) -> None:
    """Guards the public code: nothing personal may creep into what an installer would carry."""
    out = tmp_path / "Jarvis"
    files = bb.stage(out, version="test")
    assert "config.toml" in files and "jarvis/__main__.py" in files and "pyproject.toml" in files
    assert (out / "config.toml").read_text(encoding="utf-8") == (PACKAGING / "config.template.toml").read_text(
        encoding="utf-8")
    assert not [f for f in files if f.startswith(("tests/", "tile/src", "docs/", "packaging/"))]
    assert "README.md" in files  # pyproject.toml names it; uv sync fails without it
    problems = bb.privacy_problems(out, bb.personal_terms())
    assert problems == [], "\n".join(map(str, problems))


def test_build_refuses_a_bundle_with_problems(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tmp_path, "state/voice.json", "{}")
    assert bb.main(["--check-only", str(tmp_path)]) == 1
    assert "FAILED" in capsys.readouterr().out


def test_default_tile_exe_prefers_a_local_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis import tile

    built, bundled = tmp_path / "built.exe", tmp_path / "bundled.exe"
    monkeypatch.setattr(tile, "TILE_EXE", built)
    monkeypatch.setattr(tile, "BUNDLED_TILE_EXE", bundled)
    assert tile.default_tile_exe() == built  # neither exists: keep the old message about building it
    bundled.write_bytes(b"")
    assert tile.default_tile_exe() == bundled
    built.write_bytes(b"")
    assert tile.default_tile_exe() == built


def test_cleanup_without_state_is_quiet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                        capsys: pytest.CaptureFixture[str]) -> None:
    from jarvis import cleanup, creds, ducking, startup

    monkeypatch.setattr(ducking, "STATE_FILE", tmp_path / "duck.json")
    monkeypatch.setattr(startup, "shortcut_path", lambda: tmp_path / "Jarvis.lnk")
    deleted: list[str] = []
    monkeypatch.setattr(creds.keyring, "get_password", lambda s, n: "x" if n == "anthropic_api_key" else None)
    monkeypatch.setattr(creds.keyring, "delete_password", lambda s, n: deleted.append(n))
    (tmp_path / "Jarvis.lnk").write_text("")
    assert cleanup.run(PACKAGING / "config.template.toml", forget_keys=True) == 0
    out = capsys.readouterr().out
    assert "nothing to put back" in out and "removed" in out and "deleted 1" in out
    assert not (tmp_path / "Jarvis.lnk").exists()
    assert deleted == ["anthropic_api_key"]
