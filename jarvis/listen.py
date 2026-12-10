"""The voice loop: mic -> wake word -> record -> transcribe -> act."""

from __future__ import annotations

import logging
import queue
import time

from .audio import (
    FRAME_S,
    Endpointer,
    MicStream,
    SpeechDetector,
    Status,
    WakeWord,
    play_chime,
    record_command,
)
from .commandlog import CommandLog
from .commands import CommandHandler
from .config import Config
from .stt import Transcriber
from .tools import Toolbox

log = logging.getLogger(__name__)


def run_listen_loop(cfg: Config) -> None:
    print("Loading models (the first run downloads the speech model, about 250 MB)...")
    wake = WakeWord(cfg.wake.model, cfg.wake.threshold, cfg.wake.cooldown_s)
    vad = SpeechDetector(cfg.record.vad_threshold)
    stt = Transcriber(cfg.stt)
    commands = CommandLog()
    handler = CommandHandler(Toolbox(cfg), commands=commands)

    with MicStream(cfg.audio.input_device) as mic:
        where = mic.device.name if mic.device else "default mic"
        print(f"\nListening on {where}. Say \"hey Jarvis\", then a command. Ctrl+C to quit.\n")
        while True:
            try:
                frame = mic.read()
            except queue.Empty:
                log.warning("No audio from the mic for 2 seconds. Is it muted or unplugged?")
                continue

            score = wake.detect(frame)
            if score is None:
                continue

            woke_at = time.perf_counter()
            if cfg.wake.chime:
                play_chime("wake")
            print(f"[wake {score:.2f}] listening...")

            endpointer = Endpointer(
                FRAME_S, cfg.record.start_timeout_s, cfg.record.end_silence_s, cfg.record.max_s
            )
            rec = record_command(mic, vad, endpointer)

            if rec.status is Status.NO_SPEECH:
                print("  (no command heard)\n")
                commands.write(wake_score=round(score, 3), outcome="no_speech")
                wake.start_cooldown()
                continue

            text, stt_s = stt.transcribe(rec.audio)
            total_s = time.perf_counter() - woke_at
            # Time from the end of speech to text on screen: what you actually wait for.
            wait_s = stt_s + (cfg.record.end_silence_s if rec.status is Status.DONE else 0)

            print(f"  heard: {text or '(nothing)'}")
            print(
                f"  audio {rec.seconds:.1f}s, transcribe {stt_s:.2f}s, "
                f"wait after speaking ~{wait_s:.2f}s, total {total_s:.1f}s"
                + ("  [hit max length]" if rec.status is Status.MAX_LENGTH else "")
            )
            outcome = handler.handle(
                text,
                wake_score=round(score, 3),
                audio_s=round(rec.seconds, 2),
                stt_s=round(stt_s, 3),
                ended=rec.status.value,
            )
            report(outcome)
            if outcome.route != "asleep" and cfg.wake.chime:
                play_chime("ok" if outcome.ok else "fail")

            mic.clear()  # drop audio that queued up while transcribing
            wake.start_cooldown()
            if mic.dropped_frames:
                log.warning("Dropped %d mic frames so far", mic.dropped_frames)


def report(outcome) -> None:
    """Print what happened (phase 5 speaks it)."""
    if outcome.route == "asleep":
        print("  (asleep; say \"hey Jarvis, wake up\")\n")
        return
    for call, result in outcome.results:
        args = ", ".join(f"{k}={v!r}" for k, v in call.args.items())
        print(f"  -> {call.name}({args}): {'' if result.ok else 'FAILED '}{result.message}")
    if not outcome.results and outcome.reply:
        print(f"  says: {outcome.reply}")
    if outcome.pending:
        print("  (needs a yes first; spoken confirmation comes in phase 5)")
    print(f"  [{outcome.route}, {outcome.seconds:.2f}s]\n")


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
