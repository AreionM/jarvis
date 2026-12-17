"""The voice loop: mic -> wake word -> record -> transcribe -> act."""

from __future__ import annotations

import logging

from .audio import FRAME_S, MicStream
from .config import Config
from .voiceloop import VoiceLoop, report  # noqa: F401  (report is used by `jarvis do`)
from .wake import from_config

log = logging.getLogger(__name__)


def run_listen_loop(cfg: Config) -> None:
    """Console version: prints everything. `jarvis run` is the same loop with a tray icon."""
    loop = VoiceLoop(cfg)
    from .hotkeys import start_hotkeys

    start_hotkeys(cfg, loop)
    loop.run()


def run_wake_test(cfg: Config) -> None:
    """Prints the highest score of each detector each second, to help pick thresholds."""
    wake = from_config(cfg.wake, cooldown_s=0)
    thresholds = {cfg.wake.model: cfg.wake.threshold, "jarvis": cfg.wake.bare_threshold}
    with MicStream(cfg.audio.input_device) as mic:
        where = mic.device.name if mic.device else "default mic"
        names = ", ".join(f"{n} (threshold {thresholds[n]})" for n in wake.scores(mic.read()))
        print(f"Wake-word scores on {where}: {names}. Ctrl+C to stop.")
        if wake.verifier is not None:
            print("Your voice check is on: a wake also needs 'voice' at or above "
                  f"{cfg.wake.verifier_threshold}.")
        print("Say \"hey Jarvis\" a few times, then play some game audio or talk normally.\n")
        frames_per_s = round(1 / FRAME_S)
        best: dict[str, float] = {}
        n = 0
        voice = None
        while True:
            for name, s in wake.scores(mic.read()).items():
                if s > best.get(name, 0.0):
                    best[name] = s
                    if wake.verifier is not None and s >= thresholds[name]:
                        voice = wake.verifier(wake.features())
            n += 1
            if n == frames_per_s:
                parts = []
                woke = False
                for name, s in best.items():
                    parts.append(f"{name} {s:4.2f} |{'#' * int(s * 20):<20}|")
                    woke |= s >= thresholds[name]
                line = "  ".join(parts)
                if voice is not None:
                    line += f"  voice {voice:.2f}"
                    woke &= voice >= cfg.wake.verifier_threshold
                print(line + ("  <- would wake" if woke else ""))
                best, n, voice = {}, 0, None
