"""Command line: `uv run jarvis <command>`."""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys

from .config import DEFAULT_CONFIG_PATH, LOG_DIR, load_config


def _setup_logging(verbose: bool) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    file_handler = logging.handlers.RotatingFileHandler(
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis", description="Desktop voice assistant")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="path to config.toml")
    parser.add_argument("-v", "--verbose", action="store_true", help="show debug output")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("devices", help="list microphones")
    sub.add_parser("wake-test", help="show live wake-word scores")
    sub.add_parser("listen", help="the voice loop: wake word, record, transcribe, act")
    sub.add_parser("run", help="the voice loop with a tray icon and no console (what starts at logon)")
    p = sub.add_parser("startup", help="start Jarvis when you log on to Windows")
    p.add_argument("action", choices=["install", "remove", "status"])
    p = sub.add_parser("voice", help="the spoken-reply voice")
    p.add_argument("action", choices=["download", "test"])
    p.add_argument("text", nargs="*", help="what to say for 'test'")
    p = sub.add_parser("tune", help="suggestions from your command history")
    p.add_argument("what", choices=["wake", "mishears"])
    p = sub.add_parser("do", help="run a typed command as if it were spoken")
    p.add_argument("text", nargs="+")
    p = sub.add_parser("eval-router", help="check that 20 test phrases pick the right tool")
    p.add_argument("--offline", action="store_true", help="fast-path phrases only, no Claude calls")
    sub.add_parser("keys", help="store API keys in Windows Credential Manager")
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
    p.add_argument("--gain", action="store_true", help="bench: replay clips louder and leveled to see if boosting helps")
    p = sub.add_parser("replay", help="run your recorded commands through wake word, Whisper and the router")
    p = sub.add_parser("selftest", help="check that everything Jarvis needs is in place")
    p.add_argument("--online", action="store_true", help="also contact Claude (one tiny request) and Spotify")
    p.add_argument("--no-mic", action="store_true", help="skip the microphone check")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    from .tools.cli import add_parser as add_tool_parser

    add_tool_parser(sub)
    args = parser.parse_args(argv)

    _setup_logging(args.verbose)

    if args.command == "startup":
        from . import startup

        return {"install": startup.install, "remove": startup.remove, "status": startup.status}[args.action]()

    if args.command == "keys":
        from .creds import setup_interactive

        setup_interactive()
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

        return wake_tools.run_bench(cfg, gain=args.gain) if args.action == "bench" else wake_tools.train_all(cfg)
    if args.command == "replay":
        from .replay import run_replay

        return run_replay(cfg)
    if args.command == "tool":
        from .tools.cli import run as run_tool

        return run_tool(cfg, args)
    if args.command == "voice":
        from .speech import Speaker, download_voice

        if args.action == "download":
            path = download_voice(cfg.replies.voice)
            print(f"Voice saved to {path}")
            return 0
        ok = Speaker(cfg.replies).say(" ".join(args.text) or "Good evening. All systems are running.")
        print("Spoke." if ok else "Couldn't speak; see logs/jarvis.log. Did you run `jarvis voice download`?")
        return 0 if ok else 1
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
        from .tray import run_tray

        run_tray(cfg)
        return 0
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
            from .listen import run_listen_loop

            run_listen_loop(cfg)
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
