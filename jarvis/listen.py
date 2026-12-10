"""The voice loop: mic -> wake word -> record -> transcribe -> act."""

from __future__ import annotations

import logging

from .audio import FRAME_S, MicStream, WakeWord
from .config import Config
from .voiceloop import VoiceLoop, report  # noqa: F401  (report is used by `jarvis do`)

log = logging.getLogger(__name__)


def run_listen_loop(cfg: Config) -> None:
    """Console version: prints everything. `jarvis run` is the same loop with a tray icon."""
    loop = VoiceLoop(cfg)
    from .hotkeys import start_hotkeys

    start_hotkeys(cfg, loop)
    loop.run()


def run_wake_test(cfg: Config) -> None:
    """Prints the highest wake score each second, to help pick a threshold."""
    wake = WakeWord(cfg.wake.model, cfg.wake.threshold, cooldown_s=0)
    with MicStream(cfg.audio.input_device) as mic:
        where = mic.device.name if mic.device else "default mic"
        print(f"Wake-word scores on {where} (threshold {cfg.wake.threshold}). Ctrl+C to stop.")
        print("Say \"hey Jarvis\" a few times, then play some game audio or talk normally.\n")
        frames_per_s = round(1 / FRAME_S)
        best, n = 0.0, 0
        while True:
            best = max(best, wake.score(mic.read()))
            n += 1
            if n == frames_per_s:
                bar = "#" * int(best * 40)
                mark = "  <- would wake" if best >= cfg.wake.threshold else ""
                print(f"{best:4.2f} |{bar:<40}|{mark}")
                best, n = 0.0, 0
