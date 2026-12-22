"""What the first-run setup screen does, without the web page: each method is one step's action.

The page (page.html, served by server.py) calls these through a small JSON API. Settings are
written through tilesettings (the same checks as the app's Settings page); keys go straight to
Windows Credential Manager and are never sent back to the page, only whether each one is set.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from ..config import DEFAULT_CONFIG_PATH, PROJECT_ROOT, load_config
from . import catalog

log = logging.getLogger(__name__)

DONE_FILE = PROJECT_ROOT / "state" / "setup.json"
# Keys the setup screen may store. Discord and Todoist stay in Settings / `jarvis keys`.
SETUP_KEYS = ("anthropic_api_key", "spotify_client_id", "elevenlabs_api_key", "cartesia_api_key")
VOICE_LINE = "Hello. I'm Jarvis. Say hey Jarvis whenever you need me."
WAKE_TEST_S = 12.0
LINKS = {
    "claude": "https://console.anthropic.com/settings/keys",
    "spotify": "https://developer.spotify.com/dashboard",
}
LEVEL_IDLE_S = 20.0  # close the mic when the page stops asking for the level


class SetupError(Exception):
    """A plain-words reason a step didn't work, shown on the page."""


def is_done(path: Path = DONE_FILE) -> bool:
    return path.exists()


# ---------------------------------------------------------------------------
# Background jobs (downloads, Spotify sign-in): the page polls their state.

@dataclass
class Job:
    state: str = "idle"  # idle | running | done | failed
    message: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"state": self.state, "message": self.message}


# ---------------------------------------------------------------------------
# The microphone while setup runs: a level meter, and the wake-word test.

def level_of(frame: np.ndarray) -> float:
    """0..1 for the meter: -60 dBFS and below is 0, full scale is 1."""
    if frame.size == 0:
        return 0.0
    rms = float(np.sqrt(np.mean((frame.astype(np.float32) / 32768.0) ** 2)))
    if rms <= 1e-6:
        return 0.0
    return float(min(1.0, max(0.0, (20 * np.log10(rms) + 60) / 60)))


@dataclass
class WakeTest:
    """Counts wakes and the loudest wake score of each thing you said, for a sensitivity hint."""

    threshold: float
    seconds: float = WAKE_TEST_S
    started: float = field(default_factory=time.monotonic)
    heard: int = 0
    peaks: list[float] = field(default_factory=list)
    _segment: float = 0.0
    _quiet: int = 0

    ON = 0.05  # a score above this starts a "something like Jarvis" moment
    GAP_FRAMES = 10  # 0.8 s below ON ends it

    def add(self, score: float, woke: bool) -> None:
        if woke:
            self.heard += 1
        if score > self.ON:
            self._segment = max(self._segment, score)
            self._quiet = 0
        elif self._segment:
            self._quiet += 1
            if self._quiet >= self.GAP_FRAMES:
                self._close()

    def _close(self) -> None:
        if self._segment:
            self.peaks.append(round(self._segment, 3))
        self._segment, self._quiet = 0.0, 0

    @property
    def running(self) -> bool:
        return time.monotonic() - self.started < self.seconds

    def finish(self) -> None:
        self._close()

    def suggestion(self) -> float | None:
        """A lower wake sensitivity when Jarvis missed you, or None when it's fine as it is.
        Based on the quietest of your three best tries, with a margin."""
        best = sorted(self.peaks, reverse=True)[:3]
        if len(best) < 2 or self.heard >= min(3, len(best)):
            return None
        value = round(max(0.15, 0.8 * min(best)), 2)
        return value if value < self.threshold else None

    def as_dict(self) -> dict[str, Any]:
        left = max(0.0, self.seconds - (time.monotonic() - self.started))
        return {"running": self.running, "left_s": round(left, 1), "heard": self.heard,
                "tries": len(self.peaks), "suggestion": None if self.running else self.suggestion()}


class MicSession:
    """Reads the chosen mic on a thread while the page shows the meter or runs the wake test."""

    def __init__(self, device: str, threshold: float, make_mic: Callable[[str], Any] | None = None,
                 make_wake: Callable[[], Any] | None = None):
        self.device = device
        self.threshold = threshold
        self._make_mic = make_mic
        self._make_wake = make_wake
        self.level = 0.0
        self.error = ""
        self.error_at = 0.0
        self.test: WakeTest | None = None
        self.last_poll = time.monotonic()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="setup-mic", daemon=True)
        self._thread.start()

    def _open(self):
        if self._make_mic:
            return self._make_mic(self.device)
        from ..audio import MicStream

        return MicStream(self.device or None)

    def _wake(self):
        if self._make_wake:
            return self._make_wake()
        from ..wake import from_config

        return from_config(load_config().wake)

    def _run(self) -> None:
        wake = None
        try:
            with self._open() as mic:
                while not self._stop.is_set():
                    if time.monotonic() - self.last_poll > LEVEL_IDLE_S and not (self.test and self.test.running):
                        break  # the page went away: free the mic
                    try:
                        frame = mic.read(timeout=1.0)
                    except queue.Empty:  # no audio this second
                        self.level = 0.0
                        continue
                    self.level = level_of(frame)
                    test = self.test
                    if test is not None and test.running:
                        if wake is None:
                            wake = self._wake()
                        scores = wake.scores(frame)
                        detection = wake.step(scores, frame)
                        if detection is not None:
                            wake.start_cooldown()
                        # A wake from either detector counts, but the hint is for the main
                        # "hey Jarvis" model: that's the sensitivity it changes.
                        main = scores.get(getattr(wake, "model_name", ""), max(scores.values()))
                        test.add(main, detection is not None)
                    elif test is not None:
                        test.finish()
        except Exception as e:  # no such mic, device busy, unplugged
            log.warning("Setup couldn't read the microphone: %s", e)
            self.error = "Couldn't open that microphone. Is it plugged in, and allowed in Windows privacy settings?"
            self.error_at = time.monotonic()
        finally:
            self.level = 0.0

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def stop(self, wait_s: float = 1.5) -> None:
        """Stop and, unless called from the mic thread, wait until the device is closed."""
        self._stop.set()
        if threading.current_thread() is not self._thread:
            self._thread.join(timeout=wait_s)


# ---------------------------------------------------------------------------
# The steps

class Setup:
    def __init__(self, config_path: Path | str = DEFAULT_CONFIG_PATH, done_file: Path = DONE_FILE,
                 creds_module: Any = None, speaker_factory: Callable[[], Any] | None = None,
                 launcher: Callable[[], str] | None = None, mic_factory: Callable[..., MicSession] | None = None):
        self.config_path = Path(config_path)
        self.done_file = done_file
        if creds_module is None:
            from .. import creds as creds_module
        self.creds = creds_module
        self._speaker_factory = speaker_factory
        self._launcher = launcher or launch_jarvis
        self._mic_factory = mic_factory or MicSession
        self.mic: MicSession | None = None
        self.jobs: dict[str, Job] = {"voice": Job(), "spotify": Job(), "speak": Job()}
        self._lock = threading.Lock()
        self.finished = threading.Event()

    # -- reading
    def _cfg(self):
        return load_config(self.config_path)

    def job_states(self) -> dict[str, Any]:
        """Only the background jobs: cheap enough to poll while one runs."""
        return {k: j.as_dict() for k, j in self.jobs.items()} | {"spotify_set": self._key_set("spotify_client_id")}

    def open_link(self, which: str) -> dict[str, Any]:
        """Open a help page in the normal browser (the setup window's own browser is signed out of
        everything). Only these fixed pages."""
        url = LINKS.get(str(which))
        if url is None:
            raise SetupError("Unknown link.")
        import webbrowser

        webbrowser.open(url)
        return {"ok": True}

    def state(self) -> dict[str, Any]:
        from .. import tilesettings
        from ..stt import parakeet_ready
        from ..tts.piper import VOICES_DIR

        cfg = self._cfg()
        apps = {str(k).lower() for k in cfg.apps}
        found = [a.as_dict() | {"added": a.name in apps} for a in catalog.find_installed()]
        try:
            from ..tools.steam import find_steam_dir, installed_games

            steam_dir = find_steam_dir(cfg.steam.get("path") or None)
            steam = {"found": True, "games": len(installed_games(steam_dir))}
        except Exception:
            steam = {"found": False, "games": 0}
        try:
            mics = tilesettings.list_input_devices()
        except Exception:
            mics = []
        from ..tts.kokoro import KOKORO_DIR, MODEL_FILE

        kokoro = (KOKORO_DIR / MODEL_FILE).exists()
        return {
            "name": cfg.user.name,
            "mics": mics,
            "mic": cfg.audio.input_device or "",
            "apps": found,
            "steam": steam,
            "voice": {"engine": cfg.replies.engine, "piper_ready": (VOICES_DIR / f"{cfg.replies.voice}.onnx").exists(),
                      "kokoro_ready": kokoro},
            "stt_ready": parakeet_ready(),
            "keys": {k: self._key_set(k) for k in SETUP_KEYS},
            "voicemeeter": catalog.voicemeeter_edition(),
            "mixer": {"ducking": cfg.ducking.enabled, "mic_mute": cfg.discord.mute_mic_while_listening},
            "threshold": cfg.wake.threshold,
            "startup": tilesettings.get_settings(self.config_path)["values"].get("startup.logon", False),
            "done": is_done(self.done_file),
            "jobs": {k: j.as_dict() for k, j in self.jobs.items()},
        }

    def _key_set(self, name: str) -> bool:
        try:
            return bool(self.creds.get(name))
        except Exception:
            return False

    # -- writing settings
    def _set(self, key: str, value: Any) -> None:
        from .. import tilesettings

        try:
            tilesettings.set_setting(key, value, self.config_path)
        except tilesettings.RequestError as e:
            raise SetupError(str(e)) from e

    def set_name(self, name: str) -> dict[str, Any]:
        self._set("user.name", str(name or "").strip()[:40])
        return {"ok": True}

    def set_mic(self, device: str) -> dict[str, Any]:
        self._set("audio.input_device", str(device or ""))
        self._restart_mic()
        return {"ok": True}

    def _restart_mic(self) -> MicSession:
        with self._lock:
            if self.mic:
                self.mic.stop()  # waits for the device to close before opening it again
            cfg = self._cfg()

            def make_wake() -> Any:
                from ..wake import from_config

                return from_config(self._cfg().wake)

            self.mic = self._mic_factory(cfg.audio.input_device or "", cfg.wake.threshold, make_wake=make_wake)
            return self.mic

    def level(self) -> dict[str, Any]:
        mic = self.mic
        # Reopen a mic that stopped (page was away), or retry a failed one every few seconds.
        if mic is None or (not mic.alive and (not mic.error or time.monotonic() - mic.error_at > 3.0)):
            mic = self._restart_mic()
        mic.last_poll = time.monotonic()
        return {"level": round(mic.level, 3), "error": mic.error}

    def add_apps(self, names: list[str]) -> dict[str, Any]:
        wanted = {str(n).lower() for n in names}
        chosen = [a for a in catalog.find_installed() if a.name in wanted]
        if not chosen:
            return {"ok": True, "added": 0}
        from .. import tilesettings

        cfg = self._cfg()
        merged = catalog.merge_into(dict(cfg.apps), chosen)

        def change(doc: Any) -> None:
            apps = tilesettings._table(doc, ("apps",), True)
            for name, value in merged.items():
                if name not in cfg.apps:
                    apps[name] = tilesettings._inline(value) if isinstance(value, dict) else value

        try:
            tilesettings._edit(self.config_path, change)  # checks the new file loads before it replaces the old
        except tilesettings.RequestError as e:
            raise SetupError(str(e)) from e
        return {"ok": True, "added": len(merged) - len(cfg.apps)}

    def set_voice(self, engine: str) -> dict[str, Any]:
        if engine not in ("piper", "kokoro", "elevenlabs", "cartesia"):
            raise SetupError("Pick one of the voices shown.")
        key = {"elevenlabs": "elevenlabs_api_key", "cartesia": "cartesia_api_key"}.get(engine)
        if key and not self._key_set(key):
            raise SetupError("Paste your API key for that voice first.")
        self._set("replies.engine", engine)
        from ..tts import STATE_FILE

        STATE_FILE.unlink(missing_ok=True)  # a voice chosen earlier by voice command would override this pick
        if engine in ("piper", "kokoro"):
            self._download_voice(engine)
        return {"ok": True}

    def _download_voice(self, engine: str) -> None:
        job = self.jobs["voice"]
        if job.state == "running":
            return

        def run() -> None:
            try:
                if engine == "kokoro":
                    from ..tts.kokoro import download_model

                    download_model()
                else:
                    from ..speech import download_voice

                    download_voice(self._cfg().replies.voice)
                job.state, job.message = "done", "Voice ready."
            except Exception as e:
                log.warning("Voice download failed: %s", e)
                job.state, job.message = "failed", "The voice didn't download. Check the internet and try again."

        job.state, job.message = "running", "Downloading the voice..."
        threading.Thread(target=run, name="setup-voice", daemon=True).start()

    def test_voice(self) -> dict[str, Any]:
        job = self.jobs["speak"]
        if job.state == "running":
            return {"ok": True}

        def run() -> None:
            try:
                speaker = self._speaker_factory() if self._speaker_factory else self._default_speaker()
                ok = speaker.say(VOICE_LINE)
                job.state = "done" if ok else "failed"
                job.message = "" if ok else "That voice couldn't speak. Is it downloaded, and is the key right?"
            except Exception as e:
                log.warning("Voice test failed: %s", e)
                job.state, job.message = "failed", "That voice couldn't speak."

        job.state, job.message = "running", ""
        threading.Thread(target=run, name="setup-speak", daemon=True).start()
        return {"ok": True}

    def _default_speaker(self):
        from ..speech import Speaker
        from ..tts import VoiceState

        replies = self._cfg().replies
        return Speaker(replies, state=VoiceState(replies))

    def set_key(self, name: str, value: str) -> dict[str, Any]:
        if name not in SETUP_KEYS:
            raise SetupError("That key can't be set here.")
        value = str(value or "").strip()
        if not value:  # removing a key is for Settings or `jarvis keys`, never an empty box by accident
            raise SetupError("Paste the key first.")
        if len(value) > 400 or any(c.isspace() for c in value):
            raise SetupError("That doesn't look like a key: paste it again, without spaces.")
        warning = check_claude_key(value) if name == "anthropic_api_key" else ""
        self.creds.put(name, value)
        return {"ok": True, "set": True, "warning": warning}

    def spotify_login(self) -> dict[str, Any]:
        if not self._key_set("spotify_client_id"):
            raise SetupError("Paste your Spotify Client ID first.")
        job = self.jobs["spotify"]
        if job.state == "running":
            return {"ok": True}

        def run() -> None:
            try:
                from ..tools import Toolbox

                Toolbox(self._cfg()).spotify.login()
                job.state, job.message = "done", "Spotify is connected."
            except Exception as e:
                log.warning("Spotify sign-in failed: %s", e)
                job.state, job.message = "failed", f"Spotify sign-in didn't finish: {e}"

        job.state, job.message = "running", "Finish signing in in your browser..."
        threading.Thread(target=run, name="setup-spotify", daemon=True).start()
        return {"ok": True}

    def wake_test(self) -> dict[str, Any]:
        mic = self.mic if self.mic and self.mic.alive else self._restart_mic()
        mic.last_poll = time.monotonic()
        mic.test = WakeTest(self._cfg().wake.threshold)
        return mic.test.as_dict()

    def wake_status(self) -> dict[str, Any]:
        mic = self.mic
        if mic is None or mic.test is None:
            return {"running": False, "heard": 0, "tries": 0, "suggestion": None, "error": ""}
        mic.last_poll = time.monotonic()
        if not mic.test.running:
            mic.test.finish()
        return mic.test.as_dict() | {"error": mic.error}

    def set_threshold(self, value: float) -> dict[str, Any]:
        self._set("wake.threshold", float(value))
        self._restart_mic()  # the next test must listen with the new sensitivity
        return {"ok": True}

    def set_mixer(self, ducking: bool, mic_mute: bool) -> dict[str, Any]:
        self._set("ducking.enabled", bool(ducking))
        self._set("discord.mute_mic_while_listening", bool(mic_mute))
        return {"ok": True}

    def finish(self, startup: bool, start_now: bool) -> dict[str, Any]:
        result: dict[str, Any] = {"ok": True}
        try:
            self._set("startup.logon", bool(startup))
        except SetupError as e:  # not worth stopping the finish for: it's in Settings > General too
            result["startup_error"] = str(e)
        if self.mic:
            self.mic.stop()
        self.done_file.parent.mkdir(parents=True, exist_ok=True)
        self.done_file.write_text(json.dumps({"done": dt.datetime.now().isoformat(timespec="seconds")}) + "\n",
                                  encoding="utf-8")
        started = self._launcher() if start_now else "not started"
        self.finished.set()
        return result | {"jarvis": started}


def check_claude_key(key: str, client_factory: Callable[[str], Any] | None = None) -> str:
    """Raises SetupError when Claude refuses the key or can't be reached. Returns a warning when
    Claude was busy or had an error and couldn't confirm it (the key is saved anyway), else "".
    Uses a free token count, not a request."""
    from ..brain import MODEL

    try:
        if client_factory:
            client = client_factory(key)
        else:
            import anthropic

            client = anthropic.Anthropic(api_key=key, timeout=anthropic.Timeout(15.0, connect=5.0), max_retries=1)
        client.messages.count_tokens(model=MODEL, messages=[{"role": "user", "content": "hi"}])
    except Exception as e:
        status = getattr(e, "status_code", None)
        if status in (401, 403):
            raise SetupError("Claude didn't accept that key. Copy it again from console.anthropic.com.") from e
        if status is None:
            raise SetupError("Couldn't reach Claude to check the key. Check the internet and try again.") from e
        return f"Saved, but Claude couldn't confirm it just now (error {status}). If commands fail, paste it again."
    return ""


def launch_jarvis() -> str:
    """Start Jarvis with no console window, unless it is already running."""
    from .. import instance

    if instance.is_running():
        return "already running"
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([str(pythonw if pythonw.exists() else exe), "-m", "jarvis", "run"], cwd=PROJECT_ROOT,
                     creationflags=flags, close_fds=True)
    return "started"
