"""Command line: `uv run jarvis <command>`."""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys

from .config import DEFAULT_CONFIG_PATH, LOG_DIR, load_config


class _SafeRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """On Windows the rename fails while another process (the watchdog, or the app next to it) has the
    log open, and the stock handler then stops logging for good. Keep writing to the same file instead."""

    def doRollover(self) -> None:
        try:
            super().doRollover()
        except OSError:
            if self.stream is None or getattr(self.stream, "closed", False):
                self.stream = self._open()


def _setup_logging(verbose: bool) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    file_handler = _SafeRotatingFileHandler(
        LOG_DIR / "jarvis.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handlers: list[logging.Handler] = [file_handler]
    if sys.stderr is not None:  # None under pythonw (start at logon): no console to write to
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        console.setLevel(logging.DEBUG if verbose else logging.WARNING)
        handlers.append(console)
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=handlers)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per Spotify poll drowned the log



def _stt_command(cfg, args) -> int:
    from . import stt

    if args.action == "download":
        try:
            stt.download_parakeet(again=args.again)
        except Exception as e:
            print(f"Download failed: {e}")
            return 1
        if cfg.stt.engine != "parakeet":
            print('Set [stt] engine = "parakeet" (or pick it in the tile\'s settings) to use it.')
        return 0
    if args.action == "status":
        ready = stt.parakeet_ready()
        print(f"Engine in config: {cfg.stt.engine}. Parakeet downloaded: {'yes' if ready else 'no'}.")
        return 0
    # test: say something, see the text and the time
    import numpy as np

    from .audio import FRAME_S, Endpointer, MicStream, SpeechDetector, record_command

    t = stt.load_transcriber(cfg.stt, out=print)
    print(f"{t.label} ready. Say a command (Ctrl+C to stop).")
    vad = SpeechDetector(cfg.record.vad_threshold)
    with MicStream(cfg.audio.input_device) as mic:
        while True:
            rec = record_command(mic, vad, Endpointer(FRAME_S, 30.0, cfg.record.end_silence_s, cfg.record.max_s))
            text, s = t.transcribe(np.asarray(rec.audio))
            print(f"  {text or '(nothing)'}   [{s * 1000:.0f} ms for {rec.seconds:.1f} s of audio]")


def _voice_command(cfg, args) -> int:
    from .speech import Speaker
    from .tools.voice import VoiceTool
    from .tts import TTSError, VoiceState

    words = " ".join(args.text)
    if args.action == "download":
        engine = (words or "piper").lower()
        if engine == "kokoro":
            from .tts.kokoro import download_model

            print(f"Kokoro saved to {download_model()}")
        elif engine == "piper":
            from .speech import download_voice

            print(f"Voice saved to {download_voice(cfg.replies.voice)}")
        else:
            print("Only piper and kokoro download; the cloud voices need a key (`uv run jarvis keys`).")
            return 1
        return 0
    if args.action == "compare":
        from . import voicecompare

        print("Making samples of each voice...")
        page = voicecompare.run(cfg)
        print(f"Open {page} in a browser to listen side by side.")
        return 0
    if args.action == "list":
        engine = (words or "").lower()
        try:
            if engine == "elevenlabs":
                from .tts.elevenlabs import list_voices
            elif engine == "cartesia":
                from .tts.cartesia import list_voices
            else:
                print("Say which: `jarvis voice list elevenlabs` or `jarvis voice list cartesia`.")
                return 1
            for voice_id, label in list_voices():
                print(f"{voice_id}  {label}")
        except TTSError as e:
            print(e)
            return 1
        print(f"Put the id you want under [replies.voices] as {engine} = \"<id>\" in config.toml.")
        return 0
    state = VoiceState(cfg.replies)
    if args.action == "set":
        try:
            result = VoiceTool(state)("set", words)
        except Exception as e:
            print(e)
            return 1
        print(result.message)
        return 0
    speaker = Speaker(cfg.replies, state=state)
    ok = speaker.say(words or "Good evening. All systems are running.")
    print(f"Spoke with {speaker.last_used}." if ok else "Couldn't speak; see logs/jarvis.log. Did you run `jarvis voice download`?")
    return 0 if ok else 1

def wake_tools_default() -> float:
    from .wake_tools import MAX_FALSE_PER_HOUR

    return MAX_FALSE_PER_HOUR


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis", description="Desktop voice assistant")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="path to config.toml")
    parser.add_argument("-v", "--verbose", action="store_true", help="show debug output")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("devices", help="list microphones")
    sub.add_parser("wake-test", help="show live wake-word scores")
    sub.add_parser("listen", help="the voice loop: wake word, record, transcribe, act")
    p = sub.add_parser("run", help="the voice loop with a tray icon and no console (what starts at logon); restarts itself if it crashes")
    p.add_argument("--foreground", action="store_true", help="stay attached to this window (closing it quits Jarvis)")
    p.add_argument("--no-restart", action="store_true", help="don't restart after a crash (used by the watchdog itself)")
    p = sub.add_parser("startup", help="start Jarvis when you log on to Windows")
    p.add_argument("action", choices=["install", "remove", "status"])
    p = sub.add_parser("voice", help="the spoken-reply voice (download, test, set, list, compare)")
    p.add_argument("action", choices=["download", "test", "set", "list", "compare"])
    p.add_argument("text", nargs="*", help="download: piper or kokoro; set: a voice or engine; list: elevenlabs or cartesia; test: what to say")
    p = sub.add_parser("stt", help="speech recognition: download the fast Parakeet model, or test it")
    p.add_argument("action", choices=["download", "test", "status"])
    p.add_argument("--again", action="store_true", help="download: replace a damaged copy")
    p = sub.add_parser("tune", help="suggestions from your command history")
    p.add_argument("what", choices=["wake", "mishears"])
    p = sub.add_parser("do", help="run a typed command as if it were spoken")
    p.add_argument("text", nargs="+")
    p = sub.add_parser("eval-router", help="check that 20 test phrases pick the right tool")
    p.add_argument("--offline", action="store_true", help="fast-path phrases only, no Claude calls")
    sub.add_parser("keys", help="store API keys in Windows Credential Manager")
    p = sub.add_parser("setup", help="the first-run setup screen: microphone, apps, voice and accounts")
    p.add_argument("--no-window", action="store_true", help="only print the address, don't open a window")
    p = sub.add_parser("cleanup", help="before uninstalling: put back lowered audio, remove start at logon")
    p.add_argument("--forget-keys", action="store_true", help="also delete every stored key and sign-in")
    p = sub.add_parser("bench", help="speed and memory against budgets (results in logs/bench.jsonl)")
    p.add_argument("--quick", action="store_true", help="skip Whisper")
    p.add_argument("--log", action="store_true", help="instead, summarise timings of real commands")
    p = sub.add_parser("clips", help="record your own voice clips (kept on this PC) for testing the wake word")
    p.add_argument("action", choices=["record", "ambient", "list"])
    p.add_argument("--minutes", type=float, default=5.0, help="ambient: how long to record")
    p.add_argument("--room", action="store_true",
                   help="record everything from where you'd really call out in your room (far-field)")
    p.add_argument("--wake", type=int, default=24, help="wake-word takes to record")
    p.add_argument("--other", type=int, default=12, help="things that must NOT wake Jarvis")
    p.add_argument("--commands", type=int, default=12, help='"hey Jarvis, <command>" takes')
    p = sub.add_parser("wake", help="measure the wake word on your clips, or train your voice check")
    p.add_argument("action", choices=["bench", "train"])
    p.add_argument("--max-false-per-hour", type=float, default=wake_tools_default(),
                   help="train: how many false wakes an hour you accept (higher = hears you more easily)")
    p.add_argument("--verifier-threshold", type=float, default=None,
                   help="bench: try a different voice-check threshold for this run only (0 turns it off)")
    p.add_argument("--gain", action="store_true", help="bench: replay clips louder and leveled to see if boosting helps")
    p = sub.add_parser("replay", help="run your recorded commands through wake word, Whisper and the router")
    p = sub.add_parser("selftest", help="check that everything Jarvis needs is in place")
    p.add_argument("--online", action="store_true", help="also contact Claude (one tiny request) and Spotify")
    p.add_argument("--no-mic", action="store_true", help="skip the microphone check")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p = sub.add_parser("settings", help="the settings the desktop app manages (list, get, set, teach, schema)")
    p.add_argument("action", choices=["list", "get", "set", "teach", "schema"])
    p.add_argument("key", nargs="?", help="the setting (teach: what Jarvis heard)")
    p.add_argument("value", nargs="?", help="the new value (teach: what you meant)")
    p = sub.add_parser("briefing", help="the daily briefing: build it, open the page, hear it, or try the look")
    p.add_argument("action", choices=["build", "open", "say", "sample"],
                   help="build: make today's issue now; open: show the page; say: read it out; sample: the page with made-up data")
    p.add_argument("--weekly", action="store_true", help="the weekly recap instead of the daily one")
    p.add_argument("--style", choices=["redline", "cyan", "ghost", "banner"], help="sample: try another look")
    p = sub.add_parser("discord", help="the Discord link: sign in once, or check what it can see (docs/discord.md)")
    p.add_argument("action", choices=["login", "status", "watch"],
                   help="login: allow Jarvis in the Discord app (once); status: setup and what was seen; "
                   "watch: listen for 60 s and print what Discord reports (names only, no message text)")
    from .tools.cli import add_parser as add_tool_parser

    add_tool_parser(sub)
    args = parser.parse_args(argv)

    _setup_logging(args.verbose)

    if args.command == "startup":
        from . import startup

        return {"install": startup.install, "remove": startup.remove, "status": startup.status}[args.action]()

    if args.command == "settings":
        from . import tilesettings

        return tilesettings.cli(args.action, args.key, args.value, args.config)

    if args.command == "discord":
        from .discordcli import run as discord_cli

        return discord_cli(load_config(args.config), args.action)

    if args.command == "briefing":
        from .briefing.cli import run as briefing_cli

        return briefing_cli(load_config(args.config), args.action, args.weekly, args.style)

    if args.command == "setup":
        from .firstrun import server

        return server.run(args.config, window=not args.no_window)

    if args.command == "cleanup":
        from . import cleanup

        return cleanup.run(args.config, forget_keys=args.forget_keys)

    if args.command == "keys":
        from . import creds

        creds.setup_interactive()
        return 0

    if args.command == "selftest":
        from . import selftest

        return selftest.main(args.config, online=args.online, as_json=args.json, mic=not args.no_mic)

    if args.command == "clips":
        from . import clips

        if args.action == "list":
            found = clips.load_manifest()
            for kind in clips.KINDS:
                print(f"{kind:<9}{sum(c.kind == kind for c in found)} clips")
            return 0
        cfg = load_config(args.config)
        if args.action == "ambient":
            from .audio import MicStream

            print(f"Recording {args.minutes:g} minutes. Do what you normally do at the PC: talk, read aloud, "
                  "play, sit quietly. Just never say 'Jarvis'. Ctrl+C stops early (what's recorded is kept).")
            print("\nSomething to read or say while it records:\n")
            for line in clips.READING_SCRIPT:
                print("  " + line + "\n")
            try:
                with MicStream(cfg.audio.input_device) as mic:
                    n = clips.record_ambient(mic, args.minutes * 60)
            except KeyboardInterrupt:
                n = -1
            print(f"Saved ambient clips in {clips.CLIPS_DIR}." if n != -1 else "Stopped.")
            return 0
        plan = clips.session_plan(args.wake, args.other, args.commands, room=args.room)
        clips.record_session(plan, cfg.audio.input_device)
        return 0

    if args.command == "devices":
        from .audio import list_input_devices

        cfg = load_config(args.config)
        want = (cfg.audio.input_device or "").lower()
        for d in list_input_devices():
            mark = "  <- matches config" if want and want in d.name.lower() else ""
            print(f"[{d.index:>2}] {d.name}  ({d.hostapi}, {int(d.default_samplerate)} Hz){mark}")
        return 0

    cfg = load_config(args.config)
    if args.command == "wake":
        from . import wake_tools

        return wake_tools.run_bench(cfg, gain=args.gain, verifier_threshold=args.verifier_threshold) if args.action == "bench" else wake_tools.train_all(cfg, max_false_per_hour=args.max_false_per_hour)
    if args.command == "replay":
        from .replay import run_replay

        return run_replay(cfg)
    if args.command == "tool":
        from .tools.cli import run as run_tool

        return run_tool(cfg, args)
    if args.command == "voice":
        return _voice_command(cfg, args)
    if args.command == "stt":
        return _stt_command(cfg, args)
    if args.command == "tune":
        from . import tune

        entries = tune.read_log()
        if args.what == "wake":
            tune.print_wake(tune.advise_wake(entries, cfg.wake.threshold, cfg.wake.model))
        else:
            from .tools import Toolbox

            try:
                names = [g.name for g in Toolbox(cfg).steam.games()]
            except Exception:
                names = []
            tune.print_mishears(tune.find_mishears(entries, names))
        return 0
    if args.command == "bench":
        from . import bench

        if args.log:
            from .tune import read_log

            print(bench.format_log_summary(bench.summarise_log(read_log())))
            return 0
        result = bench.run_bench(cfg, quick=args.quick)
        previous = bench.save(result, quick=args.quick)
        print()
        print(bench.format_result(result, previous))
        return 1 if result.over_budget() else 0
    if args.command == "run":
        from . import instance
        from .supervisor import CRASHED, child_command, detach, detach_command, should_detach, supervise

        if not args.no_restart and instance.is_running():
            print("Jarvis is already running (look for the tray icon). Quit it from there first if you want a fresh start.")
            return 1
        if should_detach(sys.platform, sys.executable, args.foreground, args.no_restart):
            if detach(detach_command(args.config)):
                print("Jarvis is running in the background (tray icon). Closing this window is fine.")
                return 0
            print("Couldn't detach; running in this window instead.")
        if not args.no_restart:
            held = instance.acquire()  # noqa: F841 - held until exit
            if held is None:
                print("Jarvis is already running.")
                return 1
            return supervise(child_command(args.config))
        from . import crashlog

        crashlog.enable()  # a native crash leaves every thread's Python stack in logs/crash.log
        try:
            from .tray import run_tray

            return run_tray(cfg)
        except Exception:
            logging.getLogger("jarvis").exception("Jarvis crashed")
            return CRASHED
    if args.command == "do":
        from .commandlog import CommandLog
        from .commands import CommandHandler
        from .listen import report
        from .tools import Toolbox

        outcome = CommandHandler(Toolbox(cfg), commands=CommandLog()).handle(" ".join(args.text), typed=True)
        report(outcome)
        return 0 if outcome.ok else 1
    if args.command == "eval-router":
        from .commands import default_brain
        from .evalset import run_eval
        from .tools import Toolbox

        decide = None
        if not args.offline:
            brain = default_brain(Toolbox(cfg))

            def decide(text):
                d = brain.decide(text)
                return d.calls

        passed, total = run_eval(decide)
        print(f"\n{passed}/{total} picked the right tool.")
        return 0 if passed == total else 1
    try:
        if args.command == "wake-test":
            from .listen import run_wake_test

            run_wake_test(cfg)
        elif args.command == "listen":
            from . import instance
            from .listen import run_listen_loop

            held = instance.acquire()  # noqa: F841 - held until exit
            if held is None:
                print("Jarvis is already running (the tray app?). Quit it first, or both would answer.")
                return 1
            from . import crashlog

            crashlog.enable()
            run_listen_loop(cfg)
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
