"""Spoken replies. Plays whichever voice engine is chosen (see jarvis/tts) and falls back to a
local voice when a cloud one fails, so Jarvis still talks with no internet.

Speed:
- Lines already spoken once are kept on disk (VoiceCache, state/voicecache/) and play at once.
  Common lines are made ahead of time in the background (prewarm), so "Didn't catch that"
  never waits on the internet.
- A cloud voice that can stream (ElevenLabs) starts playing as the first audio arrives
  instead of after the whole reply is made.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import numpy as np

from .config import PROJECT_ROOT, RepliesConfig
from .levels import LevelFeed
from .tts import Choice, Engine, TTSError, VoiceState, make_engine
from .tts.piper import VOICES_DIR, download_voice  # noqa: F401  (download_voice is used by the CLI)

log = logging.getLogger(__name__)

CLOUD_RETRY_S = 30.0  # after a cloud failure, go straight to the local voice for this long
CACHE_DIR = PROJECT_ROOT / "state" / "voicecache"
CLOUD = ("elevenlabs", "cartesia")

# Said often enough to make ahead of time (one-off cost of a few hundred characters).
PREWARM_LINES = (
    "Didn't catch that.",
    "OK, leaving it.",
    "Say that one out loud so I can ask you first.",
    "Voicemeeter isn't running.",
    "I can't reach Claude.",
    "I can't reach Spotify.",
    "Nothing is playing.",
    "Microphone is back.",
    "I lost the microphone. I'll keep trying.",
    "Going to sleep.",
    "I'm awake.",
    "Quiet mode.",
    "Talkative mode.",
    "Normal mode.",
)


class VoiceCache:
    """Spoken lines on disk, keyed by voice, settings and text. Oldest go first past max_files."""

    def __init__(self, folder: Path = CACHE_DIR, max_files: int = 400, max_chars: int = 160):
        self.folder = folder
        self.max_files = max_files
        self.max_chars = max_chars
        self._lock = threading.Lock()

    @staticmethod
    def key(*parts: object) -> str:
        return hashlib.sha1("\x1f".join(str(p) for p in parts).encode()).hexdigest()

    def get(self, key: str) -> tuple[np.ndarray, int] | None:
        for path in self.folder.glob(f"{key}.*.npy"):  # finished files only (temp ones end .part)
            try:
                rate = int(path.name.split(".")[1])
                audio = np.load(path).astype(np.float32) / 32767.0
                path.touch()  # recently used
                return audio, rate
            except Exception as e:  # damaged or being replaced: make it again
                log.debug("Voice cache read failed for %s: %s", path.name, e)
                with contextlib.suppress(OSError):
                    path.unlink(missing_ok=True)
        return None

    def put(self, key: str, audio: np.ndarray, rate: int) -> None:
        if not len(audio):
            return
        with self._lock:
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                tmp = self.folder / f"{key}.{rate}.{threading.get_ident()}.part"
                with tmp.open("wb") as f:
                    np.save(f, (np.clip(audio, -1, 1) * 32767).astype(np.int16))
                try:
                    tmp.replace(self.folder / f"{key}.{rate}.npy")
                finally:
                    with contextlib.suppress(OSError):
                        tmp.unlink(missing_ok=True)
                files = sorted(self.folder.glob("*.npy"), key=lambda p: p.stat().st_mtime)
                for old in files[: max(0, len(files) - self.max_files)]:
                    old.unlink(missing_ok=True)
            except OSError as e:
                log.debug("Voice cache write failed: %s", e)


class StreamPlayer:
    """Plays audio as it arrives. Starts once a little is buffered so a slow network
    doesn't stutter the first word."""

    def __init__(self, rate: int, start_after_s: float = 0.25):
        self.rate = rate
        self.start_after = int(rate * start_after_s)
        self._pending: list[np.ndarray] = []
        self._buffered = 0
        self._stream: Any = None
        self._aborted = False
        self._lock = threading.Lock()

    @property
    def playing(self) -> bool:
        return self._stream is not None

    def write(self, audio: np.ndarray) -> None:
        if self._aborted:
            return
        if self._stream is None:
            self._pending.append(audio)
            self._buffered += len(audio)
            if self._buffered < self.start_after:
                return
            self._open()
            audio = np.concatenate(self._pending)
            self._pending = []
        stream = self._stream
        if stream is None or self._aborted:
            return
        try:
            stream.write(audio.astype(np.float32).reshape(-1, 1))
        except Exception:
            if not self._aborted:  # closed under us by abort(): that's the cut-off, not an error
                raise

    def _open(self) -> None:
        import sounddevice as sd

        self._stream = sd.OutputStream(samplerate=self.rate, channels=1, dtype="float32")
        self._stream.start()

    def abort(self) -> None:
        """Stop at once and drop what's queued (a cut-off reply)."""
        self._aborted = True
        self._pending = []
        stream, self._stream = self._stream, None
        if stream is not None:
            with contextlib.suppress(Exception):
                stream.abort()
            with contextlib.suppress(Exception):
                stream.close()

    def close(self) -> None:
        if self._stream is None and self._pending:
            self._open()
            assert self._stream is not None
            self._stream.write(np.concatenate(self._pending).astype(np.float32).reshape(-1, 1))
        if self._stream is not None:
            self._stream.stop()  # waits for what's queued to finish playing
            self._stream.close()


def _play(audio: np.ndarray, rate: int) -> None:
    import sounddevice as sd

    sd.play(audio, rate)
    sd.wait()


class Speaker:
    """Engines load on first use. If nothing can speak it says so in the log once and
    `say` returns False, so the caller plays a chime instead."""

    def __init__(self, cfg: RepliesConfig, state: VoiceState | None = None,
                 play: Callable[[np.ndarray, int], None] | None = None, factory=make_engine,
                 cache: VoiceCache | None = None, player: Callable[[int], StreamPlayer] = StreamPlayer):
        self.cfg = cfg
        self.cache = cache
        self._player = player
        self.state = state or VoiceState(cfg)
        self._play = play or self._default_play
        self._cancel = threading.Event()  # stop(): cut the reply being spoken
        self._cancelled = False  # the last say() was cut off
        self._current: StreamPlayer | None = None
        self._speaking = False
        self._factory = factory
        self._engines: dict[tuple[str, str], Engine] = {}
        self._cloud_down_until = 0.0
        self._warned: set[str] = set()
        self.last_used: str = ""  # "kokoro bm_george" etc., for logs and tests
        # Set by the voice loop while the tile wants levels: rate -> a feed for the visualizer.
        self.levels: Callable[[int], LevelFeed | None] = lambda rate: None

    def _default_play(self, audio: np.ndarray, rate: int) -> None:
        """Plays and waits, but gives up as soon as stop() is called."""
        import sounddevice as sd

        try:
            sd.play(audio, rate)
            try:
                stream = sd.get_stream()
            except RuntimeError:  # a very short clip may already be over
                return
            while stream.active and not self._cancel.is_set():
                time.sleep(0.02)
        finally:
            sd.stop()  # closes the output so the device is free (a no-op once finished)

    def stop(self) -> None:
        """Cut off whatever is being spoken, at once (any thread). Does nothing when silent:
        the flag is cleared at the start of the next say()."""
        if not self._speaking:
            return
        self._cancel.set()
        player = self._current
        if player is not None:
            with contextlib.suppress(Exception):
                player.abort()

    @property
    def speaking(self) -> bool:
        return self._speaking

    @property
    def interrupted(self) -> bool:
        """True if the last say() was cut off by stop()."""
        return self._cancelled

    def _feed(self, rate: int) -> LevelFeed | None:
        try:
            return self.levels(rate)
        except Exception:
            return None

    def engine(self, choice: Choice) -> Engine:
        key = (choice.engine, choice.voice)
        if key not in self._engines:
            self._engines[key] = self._factory(choice.engine, choice.voice, self.cfg)
        return self._engines[key]

    def _fallback_choice(self) -> Choice | None:
        if self.cfg.fallback == "none":
            return None
        return Choice(self.cfg.fallback, self.cfg.voice_for(self.cfg.fallback))

    def _warn_once(self, key: str, message: str) -> None:
        if key not in self._warned:
            self._warned.add(key)
            log.warning(message)

    def available(self) -> bool:
        """Can anything speak right now?"""
        choices = [self.state.choice, self._fallback_choice()]
        return any(c and self.engine(c).problem() is None for c in choices)

    def _order(self) -> list[Choice]:
        main, fallback = self.state.choice, self._fallback_choice()
        order = [main]
        if fallback and fallback != main:
            order.append(fallback)
        return order

    def _cache_key(self, choice: Choice, text: str) -> str:
        model = {"elevenlabs": self.cfg.elevenlabs_model, "cartesia": self.cfg.cartesia_model}.get(choice.engine, "")
        return VoiceCache.key(choice.engine, choice.voice, model, self.cfg.speed, text)

    def _cacheable(self, text: str) -> bool:
        return self.cache is not None and len(text) <= self.cache.max_chars

    def _usable(self, choice: Choice) -> Engine | None:
        engine = self.engine(choice)
        if choice.engine in CLOUD and time.monotonic() < self._cloud_down_until:
            return None
        problem = engine.problem()
        if problem:
            self._warn_once(f"{choice.label}:problem", f"{choice.label} can't speak: {problem}")
            return None
        return engine

    def _cloud_failed(self, choice: Choice, e: Exception) -> None:
        log.warning("%s failed: %s", choice.label, e)
        if choice.engine in CLOUD:
            self._cloud_down_until = time.monotonic() + CLOUD_RETRY_S

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        """Audio from the chosen voice, or the fallback if that one can't speak. Raises TTSError."""
        errors: list[str] = []
        for choice in self._order():
            cached = self._from_cache(choice, text)
            if cached is not None:
                self.last_used = choice.label
                return cached[0] * np.float32(self.cfg.volume), cached[1]
            engine = self._usable(choice)
            if engine is None:
                errors.append(engine_problem(self.engine(choice)) or f"{choice.label} is resting after a failure.")
                continue
            try:
                audio, rate = engine.synthesize(text)
            except TTSError as e:
                self._cloud_failed(choice, e)
                errors.append(str(e))
                continue
            self.last_used = choice.label
            if self._cacheable(text):
                assert self.cache is not None
                self.cache.put(self._cache_key(choice, text), audio, rate)
            return audio * np.float32(self.cfg.volume), rate
        raise TTSError(errors[0] if errors else "No voice is available.")

    def _from_cache(self, choice: Choice, text: str) -> tuple[np.ndarray, int] | None:
        if not self._cacheable(text):
            return None
        assert self.cache is not None
        return self.cache.get(self._cache_key(choice, text))

    def _stream_say(self, text: str) -> bool | None:
        """Speak by streaming, if the chosen voice can. True when spoken, None to fall back
        to the normal path (nothing was played)."""
        choice = self.state.choice
        if not self.cfg.stream or self._from_cache(choice, text) is not None:
            return None
        engine = self._usable(choice)
        stream = getattr(engine, "stream", None)
        if engine is None or stream is None:
            return None
        chunks: Iterator[np.ndarray] = stream(text)
        player: StreamPlayer | None = None
        feed: LevelFeed | None = None
        got: list[np.ndarray] = []
        complete = False
        try:
            for chunk in chunks:
                if self._cancel.is_set():
                    break
                if player is None:
                    player = self._player(engine.rate)  # type: ignore[attr-defined]
                    self._current = player
                    feed = self._feed(engine.rate)  # type: ignore[attr-defined]
                got.append(chunk)
                loud = chunk * np.float32(self.cfg.volume)
                if feed is not None:
                    feed.add(loud)
                player.write(loud)
                if feed is not None and not feed.started and getattr(player, "playing", True):
                    feed.start()
            if feed is not None:
                feed.start()  # a short reply may only start playing at close()
            complete = not self._cancel.is_set()
        except TTSError as e:
            if not got:  # failed before a sound: let the normal path (and fallback) try
                self._cloud_failed(choice, e)
                return None
            log.warning("%s stopped mid-reply: %s", choice.label, e)
        finally:
            self._current = None
            if player is not None:
                if self._cancel.is_set():
                    with contextlib.suppress(Exception):
                        player.abort()
                else:
                    player.close()
            if feed is not None:
                feed.stop()
            close = getattr(chunks, "close", None)
            if self._cancel.is_set() and close is not None:
                with contextlib.suppress(Exception):
                    close()  # stop downloading the rest
        if not got:
            return True if self._cancel.is_set() else None
        self.last_used = choice.label
        if complete and self._cacheable(text):  # never keep a reply that was cut off
            assert self.cache is not None
            self.cache.put(self._cache_key(choice, text), np.concatenate(got), engine.rate)  # type: ignore[attr-defined]
        return True

    def say(self, text: str) -> bool:
        """Speak and wait until done. False if speech isn't available."""
        text = text.strip()
        if not text:
            return False
        self._cancel.clear()
        self._cancelled = False
        self._speaking = True
        try:
            return self._say(text)
        finally:
            self._speaking = False
            self._cancelled = self._cancel.is_set()

    def _say(self, text: str) -> bool:
        try:
            if self._stream_say(text):
                return True
            if self._cancel.is_set():
                return True
            audio, rate = self.synthesize(text)
            if not len(audio) or self._cancel.is_set():
                return self._cancel.is_set()
            feed = self._feed(rate)
            if feed is not None:
                feed.add(audio)
                feed.start()
            try:
                self._play(audio, rate)
            finally:
                if feed is not None:
                    feed.stop()
            return True
        except TTSError as e:
            self._warn_once("nospeech", f"Speech isn't available, using chimes: {e}")
            return False
        except Exception as e:
            log.warning("Speech failed, using chimes instead: %s", e)
            return False

    def prewarm(self, lines: Iterable[str] = PREWARM_LINES) -> threading.Thread | None:
        """Make common lines ahead of time, in the background, for a cloud voice (local
        voices are quick enough). Returns the thread, or None if there's nothing to do."""
        choice = self.state.choice
        if self.cache is None or choice.engine not in CLOUD:
            return None

        def work() -> None:
            made = 0
            for line in lines:
                if self._from_cache(choice, line) is not None:
                    continue
                engine = self._usable(choice)
                if engine is None:
                    return
                try:
                    audio, rate = engine.synthesize(line)
                except TTSError as e:
                    log.info("Prewarm stopped: %s", e)
                    return
                assert self.cache is not None
                self.cache.put(self._cache_key(choice, line), audio, rate)
                made += 1
            if made:
                log.info("Made %d common replies ahead of time", made)

        t = threading.Thread(target=work, name="voice-prewarm", daemon=True)
        t.start()
        return t


def engine_problem(engine: Engine) -> str | None:
    try:
        return engine.problem()
    except Exception as e:
        return str(e)
