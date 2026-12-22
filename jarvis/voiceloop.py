"""The voice loop: mic -> wake word (or hotkey) -> record -> transcribe -> act -> reply.

Shared by `jarvis listen` (console) and `jarvis run` (tray icon, no console).
"""

from __future__ import annotations

import dataclasses
import logging
import queue
import re
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from . import commandlog
from .audio import (
    FRAME_S,
    SAMPLE_RATE,
    Endpointer,
    MicStream,
    SpeechDetector,
    Status,
    play_chime,
    record_command,
)
from .bargein import BargeIn, is_stop_phrase
from .commandlog import CommandLog
from .commands import CommandHandler, Outcome, _private, is_empty
from .config import Config
from .ducking import Ducker
from .levels import LevelFeed, bands
from .mixerworker import MixerWorker
from .replies import is_yes, plan
from .router import strip_wake
from .speech import Speaker, VoiceCache
from .timing import Stopwatch
from .tools import Toolbox
from .wake import Detection, from_config
from .wakecheck import WakeChecker

if TYPE_CHECKING:
    from .briefing.service import BriefingService
    from .discordlink import DiscordLink

log = logging.getLogger(__name__)

# Tools whose news shows as a music notice on the tile.
MUSIC_TOOLS = frozenset({"play_playlist", "play_music", "play_my_music", "now_playing", "my_listening",
                         "music_volume"})

class MicLost(Exception):
    pass


STATES = ("starting", "listening", "working", "muted", "asleep", "stopped", "error")


class VoiceLoop:
    def __init__(self, cfg: Config, out: Callable[[str], None] = print,
                 on_state: Callable[..., None] | None = None,
                 on_event: Callable[..., None] | None = None):
        self.cfg = cfg
        self.out = out
        self.on_state = on_state or (lambda s, **kw: None)
        # For the desktop tile: on_event(kind, **data), e.g. ("command", text=..., ok=...).
        self.on_event = on_event or (lambda kind, **data: None)
        self.stop = threading.Event()
        self.trigger = threading.Event()  # push-to-talk / "Talk now"
        self.listening_muted = False
        self.tile_answer: bool | None = None  # a Yes/No from the tile during a confirmation
        self._notices = 0  # numbers the tile's pop-up notices so they stack
        # The tile sets this while its visualizer is showing; levels cost nothing otherwise.
        self.levels_on: Callable[[], bool] = lambda: False
        self.busy = threading.Lock()  # one command at a time, spoken or typed
        self.state = "starting"
        self.commands = CommandLog()
        self.toolbox = Toolbox(cfg)
        self.handler = CommandHandler(self.toolbox, commands=self.commands, on_thinking=self._thinking)
        self.speaker = Speaker(cfg.replies, state=self.toolbox.voice_state, cache=VoiceCache())
        self.speaker.levels = self._voice_levels
        self._mixworker: MixerWorker | None = None
        self._early_mute = False  # mic muted on a wake candidate that may yet be turned down
        self._in_followup = False  # the command being handled is a follow-up (the log and tile mark it)
        self._followup_ok = False  # the last command was a spoken answer: listen again without the wake word
        self.checker: WakeChecker | None = None  # "did you say Jarvis?" after a wake (needs the fast recognizer)
        self.discord: DiscordLink | None = None  # the Discord link (v1.7), if [discord] enabled
        self.briefing: BriefingService | None = None  # once loaded (v1.6), if [briefing] enabled
        self._frames_idle = 0  # frames since the last check for due reminders and the briefing offer
        self._idle_fail_until = 0.0  # after a failing check, wait a minute before the next
        self._mic: MicStream | None = None  # the open mic, while listening
        self._loop_thread: threading.Thread | None = None  # the thread that reads it
        self._barge_detection: Detection | None = None  # "Jarvis ..." heard while Jarvis was talking
        self._interrupted = False  # the last spoken reply was cut off
        self.page_read = threading.Event()  # the briefing page's HEAR IT, done on this thread

    @property
    def mixworker(self) -> MixerWorker:
        """Voicemeeter changes (mic mute, ducking) on a background thread, so the audio
        loop never waits on them. Built on first use, from the current toolbox."""
        if self._mixworker is None:
            vm = self.toolbox.voicemeeter
            self._mixworker = MixerWorker(vm, Ducker(self.cfg.ducking, vm))
        return self._mixworker

    def _mute_mic(self, on: bool) -> None:
        """Mute the mic in Voicemeeter while Jarvis listens, so Discord doesn't hear the command."""
        if self.cfg.discord.mute_mic_while_listening:
            self.mixworker.mute_mic(on)

    def _on_wake_candidate(self, phrase: str) -> None:
        # The first frame over the threshold: mute now rather than after the peak wait,
        # unless the word check will confirm it first (a whistle must not mute you).
        if not self.listening_muted:
            if self.checker is None:
                self._early_mute = True
                self._mute_mic(True)
            # While you speak, make sure the line to Claude is open (free, skipped if fresh).
            self.handler.warm_brain(if_idle_s=60.0)

    # -- controls (safe to call from other threads) ---------------------------

    def toggle_mute(self) -> None:
        self.listening_muted = not self.listening_muted
        if self.checker is not None:
            self.checker.clear()  # audio from before the mute isn't judged after it
        self.out("Listening muted." if self.listening_muted else "Listening again.")
        self._idle_state()
        play_chime("fail" if self.listening_muted else "ok")

    def talk_now(self) -> None:
        self.trigger.set()

    def stop_talking(self) -> bool:
        """Cut Jarvis off while he speaks (hotkey, tray, tile button; any thread). True if he was speaking.
        When he's silent this does nothing."""
        speaking = bool(getattr(self.speaker, "speaking", False))
        if speaking:
            self.speaker.stop()
        return speaking

    def _set_state(self, state: str, **extra) -> None:
        if state != self.state or extra:  # a follow-up turn repeats the state with new details
            self.state = state
            self.on_state(state, **extra)

    def _idle_state(self) -> None:
        if self.listening_muted:
            self._set_state("muted")
        elif self.toolbox.assistant.asleep:
            self._set_state("asleep")
        else:
            self._set_state("listening")

    # -- main loop ----------------------------------------------------------

    def load(self) -> None:
        self.mixworker.recover()  # sound left low by a crash
        self.mixworker.warm()  # log in now, so the first mic mute is instant
        self.out("Loading models (the first run downloads the speech model, about 250 MB)...")
        from .stt import load_transcriber

        self.wake = from_config(self.cfg.wake)
        self.wake.on_candidate = self._on_wake_candidate
        self.wake.on_reject = lambda phrase, peak, v: self.commands.write(
            outcome="wake_rejected", wake_phrase=phrase, wake_score=round(peak, 3), wake_verifier=round(v, 3))
        if self.cfg.wake.verifier and self.wake.verifier is None:
            self.out("Any voice can wake Jarvis. To make it yours: uv run jarvis wake train")
        self.vad = SpeechDetector(self.cfg.record.vad_threshold)
        self.stt = load_transcriber(self._stt_config(), out=self.out)
        self.checker = self._build_checker()
        self.handler.warm_brain()  # connect to Claude now, not on the first command
        self._start_briefing()
        self._start_discord()
        self.speaker.prewarm()  # common replies made ahead of time, in the background
        if not self.speaker.available():
            self.out("No voice ready yet, so replies are chimes. Run: uv run jarvis voice download")

    def _start_briefing(self) -> None:
        if not self.cfg.briefing.enabled:
            return
        try:
            from .briefing.service import BriefingService

            self.briefing = BriefingService(self.cfg, self.toolbox)
            self.briefing.on_read = self._read_briefing_from_page
            self.briefing.on_status = lambda ready, seen: self.on_event("briefing", ready=ready, seen=seen)
            self.toolbox.set_briefing(self.briefing)
            self.briefing.start()
        except Exception:  # the briefing is extra: never stop Jarvis over it
            log.exception("Briefing service failed to start")
            self.briefing = None

    def _start_discord(self) -> None:
        """The Discord link (v1.7), only when [discord] enabled. It keeps retrying until Discord is up."""
        if not self.cfg.discord.enabled:
            return
        try:
            from .config import PROJECT_ROOT
            from .discordlink import DiscordLink

            self.discord = DiscordLink(self.cfg.discord, notify=self.on_event, reminders=self.toolbox.reminders,
                                       people_path=PROJECT_ROOT / "state" / "discord-people.json")
            self.discord.save_servers = lambda names: self._save_discord_setting("discord.watch_servers", names)
            self.discord.save_setting = self._save_discord_setting
            self.toolbox.set_discord(self.discord)
            self.discord.start()
        except Exception:  # extra: never stop Jarvis over it
            log.exception("Discord link failed to start")
            self.discord = None

    def _save_discord_setting(self, key: str, value: object) -> None:
        """A Discord setting changed by voice ("start monitoring X"): saved like the settings page does,
        and applied to the running config."""
        from . import tilesettings

        tilesettings.set_setting(key, value)
        tilesettings.apply_live(self.cfg, tilesettings.DEFAULT_CONFIG_PATH, key)

    def _build_checker(self) -> WakeChecker | None:
        w = self.cfg.wake
        if not w.check:
            return None
        if getattr(self.stt, "label", "") != "Parakeet":
            # Whisper takes about 2 s: too slow to run on every wake.
            self.out("The word check after a wake needs the fast speech model (uv run jarvis stt download).")
            return None
        return WakeChecker(self.stt, w.check_window_s, w.check_match)

    def _wake_confirmed(self, detection: Detection) -> bool:
        """True if Jarvis should act on this wake. With the word check on, the recognizer must
        hear "Jarvis" in the last moment of audio; otherwise the wake is dropped quietly."""
        if self.checker is None:
            return True
        try:
            result = self.checker.check()
        except Exception:  # a broken check must never lock you out
            log.exception("Wake check failed; letting the wake through")
            return True
        if result.passed:
            self.out(f"  (heard {result.text!r} in {result.seconds:.2f}s)")
            return True
        self.out(f"[wake {detection.phrase} {detection.peak:.2f}] ignored: heard {result.text or '(nothing)'!r}")
        self.commands.write(outcome="wake_rejected", wake_phrase=detection.phrase,
                            wake_score=round(detection.peak, 3), wake_check=result.text,
                            wake_check_s=round(result.seconds, 3))
        return False

    def _stt_config(self):
        """The [stt] settings plus installed game names, so Whisper spells them right."""
        stt = self.cfg.stt
        if not stt.add_game_names:
            return stt
        try:
            games = self.toolbox.steam.vocabulary(stt.max_game_names)
        except Exception as e:
            log.info("No game names for Whisper: %s", e)
            return stt
        merged = list(dict.fromkeys(stt.vocabulary + games))
        return dataclasses.replace(stt, vocabulary=merged)

    def run(self) -> None:
        """Runs until stop is set. If the mic disappears (unplugged, driver reset),
        keeps trying to reopen it instead of exiting."""
        self.load()
        delay = 2.0
        told = False
        while not self.stop.is_set():
            try:
                with MicStream(self.cfg.audio.input_device) as mic:
                    if told:
                        self._say_problem("Microphone is back.")
                    delay, told = 2.0, False
                    self._listen(mic)
            except MicLost as e:
                log.warning("%s Reopening.", e)
            except Exception as e:  # device missing or failed to open
                log.warning("Can't open the mic: %s", e)
            if self.stop.is_set():
                break
            self._set_state("error")
            if not told:
                self._say_problem("I lost the microphone. I'll keep trying.")
                told = True
            self.stop.wait(delay)
            delay = min(delay * 2, 30.0)
        if self._mixworker is not None:
            self._mixworker.close()  # puts mic and sound back first
        if self.briefing is not None:
            self.briefing.stop()
        if self.discord is not None:
            self.discord.close()
        self._set_state("stopped")

    def _say_problem(self, text: str) -> None:
        self.out(text)
        if not self.speaker.say(text):
            play_chime("fail")

    def _undo_early_mute(self) -> None:
        """A wake candidate muted the mic but no command followed: give it back."""
        if self._early_mute:
            self._early_mute = False
            self._mute_mic(False)

    def _listen(self, mic: MicStream) -> None:
        self._mic = mic
        self._loop_thread = threading.current_thread()
        try:
            self._listen_frames(mic)
        finally:
            self._mic = None
            self._undo_early_mute()  # mic lost or stopping mid-decision

    def _listen_frames(self, mic: MicStream) -> None:
        where = mic.device.name if mic.device else "default mic"
        self.out(f"Listening on {where}. Say \"hey Jarvis\", then a command. Ctrl+C to quit.")
        self._idle_state()
        silent_reads = 0
        while not self.stop.is_set():
            try:
                frame = mic.read()
                silent_reads = 0
            except queue.Empty:
                silent_reads += 1
                log.warning("No audio from the mic for 2 seconds. Is it muted or unplugged?")
                if silent_reads >= 5:
                    raise MicLost("No audio from the mic for 10 seconds.") from None
                continue
            detection: Detection | None
            if self.trigger.is_set():
                self.trigger.clear()
                detection = None
            elif self.listening_muted:
                self.wake.reset()  # drop any half-decided wake from before the mute
                self._undo_early_mute()
                continue
            elif self._idle_check(mic):
                continue  # a reminder or the briefing offer was handled
            else:
                if self.checker is not None:
                    self.checker.feed(frame)
                detection = self.wake.detect(frame)
                if detection is None:
                    if not self.wake.deciding:  # turned down after all
                        self._undo_early_mute()
                    continue
                if not self._wake_confirmed(detection):
                    self.wake.start_cooldown()  # a short quiet spell, so one noise isn't judged twice
                    if self.checker is not None:
                        self.checker.clear()  # the next check shouldn't hear the rejected noise
                    continue
            try:
                with self.busy:
                    self._followup_ok = False
                    self._command(mic, detection)
                    turns = 0
                    while not self.stop.is_set():
                        if self._barge_detection is not None:
                            # "Jarvis ..." said over a reply (also over a follow-up's): he stopped,
                            # now take the new command.
                            again, self._barge_detection = self._barge_detection, None
                            self._followup_ok = False
                            self._command(mic, again, barged=True)
                            continue
                        if not (self._followup_ok and turns < self.cfg.followup.max_turns
                                and not self.listening_muted):
                            break
                        turns += 1
                        self._followup_ok = False
                        mic.clear()  # not our own voice
                        self._command(mic, None, followup=turns)
            except Exception:
                # One bad command must never stop Jarvis.
                log.exception("Command failed")
                play_chime("fail")
            finally:
                self._in_followup = False
                self._barge_detection = None
                self._early_mute = False
                self.mixworker.restore()
                self._mute_mic(False)
                mic.clear()  # drop audio that queued up while busy (and our own voice)
                self.wake.start_cooldown()
                if self.checker is not None:
                    self.checker.clear()
                self._idle_state()
            if mic.dropped_frames:
                log.debug("Dropped %d mic frames so far", mic.dropped_frames)

    # -- reminders and the briefing (v1.6) ------------------------------------------------------------

    IDLE_CHECK_FRAMES = 12  # about once a second

    def _idle_check(self, mic: MicStream) -> bool:
        """Between wake words, about once a second: say reminders that came due, and offer the day's
        briefing. True when something was handled (the frame is then not used for the wake word)."""
        self._frames_idle += 1
        if self._frames_idle < self.IDLE_CHECK_FRAMES or self.wake.deciding:
            return False
        self._frames_idle = 0
        if self.toolbox.assistant.asleep or time.monotonic() < self._idle_fail_until:
            return False
        task: Callable[[], None] | None = None
        try:
            due = self.toolbox.reminders.coming_due()
            if due:
                task = lambda: self._announce_reminders(due)  # noqa: E731
            elif self.page_read.is_set():
                task = self._read_briefing
            elif self.briefing is not None and self.briefing.should_offer():
                task = lambda: self._offer_briefing(mic)  # noqa: E731
        except Exception:
            log.exception("Reminder or briefing check failed")
            self._idle_fail_until = time.monotonic() + 60
        if task is None:
            return False
        try:
            task()
        except Exception:  # never let the extras stop the listening
            log.exception("Reminder or briefing failed")
            self._idle_fail_until = time.monotonic() + 60
        finally:
            self.page_read.clear()
            self._after_idle_task(mic)
        return True

    def _after_idle_task(self, mic: MicStream) -> None:
        self.mixworker.restore()
        mic.clear()  # not our own voice
        self.wake.start_cooldown()
        if self.checker is not None:
            self.checker.clear()
        self._idle_state()

    def _announce_reminders(self, due: list) -> None:
        texts = [r.text for r in due]
        line = f"Reminder: {texts[0]}." if len(texts) == 1 else f"{len(texts)} reminders: " + ", and ".join(texts[:3]) + "."
        self.toolbox.reminders.mark_said([r.id for r in due])
        self.out(f"[reminder] {line}")
        self.commands.write(outcome="reminder", reminders=texts)
        self._notices += 1
        try:  # away from the PC: the notice stays until you dismiss it
            from .briefing.service import ACTIVE_S, idle_seconds

            away = idle_seconds() > ACTIVE_S
        except Exception:
            away = False
        self.on_event("notice", id=f"cmd-{self._notices}", level="quiet", title="Reminder", text=line, sticky=away)
        with self.busy:
            if self.toolbox.assistant.mode == "quiet" or not self._say(line):
                play_chime("ok")

    def _say(self, text: str) -> bool:
        self.mixworker.duck(self.cfg.ducking.reply_db)
        self._set_state("speaking")
        try:
            return self._speak(text)
        finally:
            self.mixworker.restore()

    def _speak(self, text: str) -> bool:
        """Say it, listening meanwhile for an interruption (see jarvis/bargein.py). Only on the
        listening thread, which is the one that owns the mic."""
        mic, b = self._mic, self.cfg.bargein
        self._interrupted = False
        if (mic is None or not b.enabled or not (b.stop_words or b.wake)
                or threading.current_thread() is not self._loop_thread):
            ok = self.speaker.say(text)
            self._interrupted = self.speaker.interrupted
            return ok
        barge = BargeIn(mic, self.wake, self.vad, self.stt if b.stop_words and getattr(self.stt, "label", "") == "Parakeet" else None, text, self.speaker.stop,
                        feed=self.checker.feed if self.checker is not None else None,
                        confirm=self._wake_confirmed, stop_words=b.stop_words, use_wake=b.wake,
                        check_every_s=b.check_every_s)
        barge.start()
        try:
            ok = self.speaker.say(text)
        finally:
            result = barge.finish()
            self.wake.start_cooldown()  # his own voice may still be in the wake model's window
            if self.checker is not None:
                self.checker.clear()
        self._interrupted = self.speaker.interrupted
        if result.kind == "wake":
            self._barge_detection = result.detection
            self.out("  (interrupted by \"Jarvis\")")
        elif result.kind == "stop":
            mic.clear()  # his cut-off voice isn't a command
            self.out(f"  (stopped: heard {result.heard!r})")
        elif self._interrupted:
            self.out("  (stopped)")
        return ok

    def _offer_briefing(self, mic: MicStream) -> None:
        """ "Your briefing's ready." and a yes/no, like closing an app. Asked once a day."""
        assert self.briefing is not None
        self.briefing.mark_offered("offered")
        quiet = self.toolbox.assistant.mode == "quiet"
        prompt = "Your briefing's ready. Want to hear it?"
        self.out(f"[briefing] {prompt}")
        if quiet:  # chimes only: the tile says it instead
            self.on_event("notice", id="briefing", level="quiet", title="Briefing ready",
                          text="Say \"brief me\" to hear it, or \"show my briefing\".", sticky=False)
            return
        with self.busy:
            self._set_state("confirm", prompt=prompt)
            self.tile_answer = None
            self.on_event("notice", id="confirm", level="confirm", title="Your briefing's ready", text=prompt, sticky=True)
            try:
                if not self._say(prompt):
                    play_chime("ok")
                mic.clear()
                self.mixworker.duck()
                rec = self._record(mic, start_timeout_s=6.0, short_wait=False)
                if self.tile_answer is not None:
                    answer = "yes" if self.tile_answer else "no"
                else:
                    answer = "" if rec.status is Status.NO_SPEECH else self.stt.transcribe(rec.audio)[0]
            finally:
                self.on_event("notice", id="confirm", level="confirm", title="", text="", sticky=False)
                self.mixworker.restore()
            self.out(f"  answer: {answer or '(nothing)'}")
            yes = is_yes(answer) or bool(re.search(r"\b(go on|hit me|let's hear it|read it|brief me)\b", answer.lower()))
            self.commands.write(outcome="briefing_offer", answer=answer, ok=yes)
            self.briefing.mark_offered("yes" if yes else "no" if answer else "no answer")
            if yes:
                result = self.toolbox.run("briefing", {"action": "both"})
                self.out(f"  -> briefing: {result.message}")
                if not self._say(result.message):
                    play_chime("ok" if result.ok else "fail")
            else:
                self.on_event("notice", id="briefing", level="quiet", title="Briefing",
                              text="Say \"brief me\" whenever you want it.", sticky=False)
                if answer and not self._say("Whenever you're ready."):
                    play_chime("ok")

    def _read_briefing_from_page(self) -> None:
        """The page's HEAR IT button, called on the page server's thread: only asks; the voice loop
        reads it on its own thread within a second (so it isn't listening to itself meanwhile).
        Clicks while one is waiting count once."""
        self.page_read.set()

    def _read_briefing(self) -> None:
        with self.busy:
            result = self.toolbox.run("briefing", {"action": "read"})
            self.out(f"[briefing] {result.message}")
            if not self._say(result.message):
                play_chime("ok" if result.ok else "fail")

    def _emit_level(self, values: list[float]) -> None:
        self.on_event("level", bands=values)

    def _mic_level(self, frame) -> None:
        try:
            self._emit_level(bands(frame, SAMPLE_RATE))
        except Exception:
            log.debug("Mic level failed", exc_info=True)

    def _voice_levels(self, rate: int) -> LevelFeed | None:
        return LevelFeed(self._emit_level, rate) if self.levels_on() else None

    def _record(self, mic: MicStream, start_timeout_s: float | None = None, preroll=None, short_wait: bool = True,
                on_speech: Callable[[], None] | None = None):
        r = self.cfg.record
        endpointer = Endpointer(FRAME_S, start_timeout_s or r.start_timeout_s, r.end_silence_s, r.max_s,
                                r.short_speech_s if short_wait else 0.0, r.short_end_silence_s)
        self._mute_mic(True)
        fired = False
        level = self._mic_level if self.levels_on() else None

        def on_frame(frame) -> None:
            nonlocal fired
            if on_speech is not None and not fired and endpointer.heard_speech:
                fired = True
                on_speech()  # the follow-up window turns into "working" as you start talking
            if level is not None:
                level(frame)

        try:
            return record_command(mic, self.vad, endpointer, preroll=preroll,
                                  on_frame=on_frame if (level is not None or on_speech is not None) else None)
        finally:
            self._mute_mic(False)  # friends hear you again while Jarvis works and answers

    def _command(self, mic: MicStream, detection: Detection | None, followup: int = 0,
                 barged: bool = False) -> None:
        """detection is None for push-to-talk and for a follow-up (no wake word, after an answer);
        followup is then the turn number (1, 2, ...)."""
        self._in_followup = bool(followup)
        if followup:
            if self.listening_muted or self.toolbox.assistant.asleep:
                return  # never open a follow-up window while muted or asleep
            f = self.cfg.followup
            self._set_state("followup", window_s=f.window_s, turn=followup, max_turns=f.max_turns)
        else:
            self._set_state("working")
        sw = Stopwatch()
        self._mute_mic(True)  # first: Discord shouldn't hear the command
        self.mixworker.duck()
        if self.cfg.wake.chime and not followup:
            play_chime("wake")
        if followup:
            self.out("[follow-up] listening...")
            wake: dict = {"wake_score": None, "followup": True}
        elif detection is None:
            self.out("[hotkey] listening...")
            wake = {"wake_score": None}
        else:
            v = "" if detection.verifier is None else f", voice {detection.verifier:.2f}"
            self.out(f"[wake {detection.phrase} {detection.peak:.2f}{v}] listening...")
            # wake_score is the peak (what `jarvis tune wake` uses); wake_first the frame that crossed.
            wake = {"wake_score": round(detection.peak, 3), "wake_first": round(detection.score, 3),
                    "wake_phrase": detection.phrase}
            if detection.verifier is not None:
                wake["wake_verifier"] = round(detection.verifier, 3)

        with sw.stage("record"):
            rec = self._record(mic, preroll=detection.frames if detection else None,
                               start_timeout_s=self.cfg.followup.window_s if followup else None,
                               on_speech=(lambda: None if self.listening_muted else self._set_state("working"))
                               if followup else None)
        if rec.status is Status.NO_SPEECH:
            self.out("  (no follow-up)\n" if followup else "  (no command heard)\n")
            if not followup:
                self.commands.write(**wake, outcome="no_speech", timings=sw.as_dict())
            return

        # Recording is over: bring the sound back now, so a volume command works from the
        # real level (not the ducked one) and you aren't left in a dip while Jarvis thinks.
        self.mixworker.restore()
        with sw.stage("stt"):
            text, stt_s = self.stt.transcribe(rec.audio)
        endpoint_s = rec.end_silence_s
        wait_s = stt_s + endpoint_s
        self.out(f"  heard: {text or '(nothing)'}  (transcribe {stt_s:.2f}s, waited ~{wait_s:.2f}s)")
        raw = text
        text = strip_wake(text)
        if followup and is_empty(text):
            self.out("  (nothing to follow up on)\n")  # room noise after an answer: say nothing
            return
        if detection is not None and is_empty(text):
            # Only the wake word made it in ("Jarvis" ... pause): keep listening for the
            # command itself instead of answering "Didn't catch that".
            self.out("  (just the wake word; still listening)")
            self.mixworker.duck()
            with sw.stage("record"):
                rec = self._record(mic)
            self.mixworker.restore()
            if rec.status is Status.NO_SPEECH:
                self.out("  (no command heard)\n")
                self.commands.write(**wake, outcome="no_speech", heard_raw=raw, relistened=True,
                                    timings=sw.as_dict())
                return
            with sw.stage("stt"):
                raw, more_s = self.stt.transcribe(rec.audio)
            stt_s += more_s
            wake["relistened"] = True
            text = strip_wake(raw)
            self.out(f"  heard: {raw or '(nothing)'}  (transcribe {more_s:.2f}s)")
        if barged and is_stop_phrase(text):
            # "Jarvis, stop" over a reply: he's already quiet. Not a command for the music.
            self.out("  (stop: nothing more to say)\n")
            self.commands.write(**wake, outcome="stopped_talking", heard_raw=raw, timings=sw.as_dict())
            return
        if raw != text:
            wake["heard_raw"] = raw
        # Sound back at its real level, and the mic unmute done, before a volume or mute command
        # (which would otherwise race the queued requests). Normally a few ms.
        if not self.mixworker.flush(0.3):
            self.mixworker.flush(2.0)
        if followup and len(text.split()) < 2:
            self.out("  (too short to be a follow-up)\n")
            return
        outcome = self.handler.process(text, claude_only=bool(followup))
        for stage, seconds in outcome.timings.items():
            sw.add(stage, seconds)
        # What you actually wait for: end-of-speech silence, transcription, then deciding and acting.
        sw.add("after_speech", endpoint_s + stt_s + outcome.seconds)
        report(outcome, self.out)
        self._tell_tile(outcome, sw.as_dict().get("after_speech"))
        ts = commandlog.now()  # when it happened, not when the (possibly long) reply finished
        try:
            with sw.stage("reply"):
                self.respond(outcome)
        finally:
            self.handler.log(
                outcome, ts=ts, **wake, audio_s=round(rec.seconds, 2), stt_s=round(stt_s, 3),
                ended=rec.status.value, timings=sw.as_dict(),
            )
        if outcome.pending:
            self._confirm(mic, outcome)
        else:
            self._followup_ok = self._wants_followup(outcome) and not self._interrupted
        log.info("Command done in %.1fs", sw.elapsed())

    def _wants_followup(self, outcome: Outcome) -> bool:
        """Keep listening only after Claude answered a question out loud (no tool ran): chatter after an
        action like "skip" must not turn into commands."""
        if not self.cfg.followup.enabled or outcome.route != "claude" or outcome.results or not outcome.ok:
            return False
        return bool(plan(self.toolbox.assistant.mode, outcome).speak)

    def run_typed(self, text: str) -> Outcome:
        """A command typed in the tile's console: same handler, same replies, one at a time."""
        with self.busy:
            self._set_state("working")
            try:
                outcome = self.handler.process(text)
                if outcome.pending:  # closing an app asks out loud first
                    outcome = Outcome(text, "typed", reply="Say that one out loud so I can ask you first.",
                                      ok=False, news=True)
                self._tell_tile(outcome, outcome.seconds)
                self.handler.log(outcome, typed=True)
                self.respond(outcome)
                return outcome
            finally:
                self.mixworker.restore()
                self._idle_state()

    def _thinking(self) -> None:
        if self.cfg.replies.thinking_tick:
            play_chime("tick")

    def _tell_tile(self, outcome: Outcome, seconds: float | None = None) -> None:
        try:
            call, result = outcome.results[0] if outcome.results else (None, None)
            self.on_event("command", text=outcome.text, route=outcome.route, ok=outcome.ok,
                          tool=call.name if call else None, result=result.message if result else outcome.reply,
                          seconds=seconds, **({"followup": True} if self._in_followup else {}))
        except Exception:
            log.exception("Couldn't tell the tile about a command")

    def respond(self, outcome: Outcome) -> None:
        reply = plan(self.toolbox.assistant.mode, outcome)
        text = reply.speak or outcome.reply or ""
        if reply.speak:
            self.mixworker.duck(self.cfg.ducking.reply_db)
            self._set_state("speaking")
        if text and outcome.news:
            self.on_event("reply", text=text, spoken=bool(reply.speak))
        self._notice(outcome, spoken=bool(reply.speak))
        if reply.speak and self._speak(reply.speak):
            return
        if reply.chime:
            play_chime(reply.chime)

    def _notice(self, outcome: Outcome, spoken: bool) -> None:
        """Pop-up for the compact, banner and pill tiles (the full tile's log already shows it):
        problems always, news only when it wasn't said out loud (quiet mode)."""
        text = outcome.reply
        if outcome.route in ("asleep", "empty") or outcome.pending or not text:
            return
        tool = outcome.results[0][0].name if outcome.results else None
        if not outcome.ok:
            level, title = "error", "That didn't work"
        elif outcome.news and not spoken:
            level = "spotify" if tool in MUSIC_TOOLS else "steam" if tool == "launch_game" else "quiet"
            title = {"spotify": "Music", "steam": "Game"}.get(level, "Jarvis")
        else:
            return
        self._notices += 1
        self.on_event("notice", id=f"cmd-{self._notices}", level=level, title=title, text=text, sticky=False)

    def _confirm(self, mic: MicStream, outcome: Outcome) -> None:
        assert outcome.pending
        self._set_state("confirm")
        self.tile_answer = None
        self.on_event("notice", id="confirm", level="confirm", title="Waiting for your answer",
                      text=outcome.reply, sticky=True)
        if self._barge_detection is not None:
            self._barge_detection = None  # "Jarvis, yes" over the question: its frames are already queued
        else:
            mic.clear()
        self.mixworker.duck()
        rec = self._record(mic, start_timeout_s=5.0, short_wait=False)  # "yes"/"no" are short on purpose
        if self.tile_answer is not None:  # Yes/No clicked on the tile while listening
            answer = "yes" if self.tile_answer else "no"
        else:
            answer = "" if rec.status is Status.NO_SPEECH else self.stt.transcribe(rec.audio)[0]
        self.on_event("notice", id="confirm", level="confirm", title="", text="", sticky=False)
        self.out(f"  answer: {answer or '(nothing)'}")
        if is_yes(answer):
            result = self.toolbox.run(outcome.pending.name, outcome.pending.args)
            self.commands.write(text=answer, route="confirm", tool=outcome.pending.name, ok=result.ok,
                                result=result.message)
            done = Outcome(answer, "confirm", results=[(outcome.pending, result)], reply=result.message,
                           ok=result.ok, news=result.news)
        else:
            self.commands.write(text=answer, route="confirm", tool=outcome.pending.name, ok=False,
                                result="declined")
            done = Outcome(answer, "confirm", reply="OK, leaving it.", ok=True, news=True)
        report(done, self.out)
        self.respond(done)


def report(outcome: Outcome, out: Callable[[str], None] = print) -> None:
    """Print what happened."""
    if outcome.route == "asleep":
        out("  (asleep; say \"hey Jarvis, wake up\")\n")
        return
    private = _private(outcome)  # what friends wrote goes to the console and the log only as "(private)"
    for call, result in outcome.results:
        args = ", ".join(f"{k}={v!r}" for k, v in call.args.items())
        out(f"  -> {call.name}({args}): {'' if result.ok else 'FAILED '}{'(private)' if private else result.message}")
    if not outcome.results and outcome.reply:
        out(f"  says: {'(private)' if private else outcome.reply}")
    out(f"  [{outcome.route}, {outcome.seconds:.2f}s]\n")
