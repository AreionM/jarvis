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
    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    console.setLevel(logging.DEBUG if verbose else logging.WARNING)
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=[file_handler, console])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis", description="Desktop voice assistant")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="path to config.toml")
    parser.add_argument("-v", "--verbose", action="store_true", help="show debug output")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("devices", help="list microphones")
    sub.add_parser("wake-test", help="show live wake-word scores")
    sub.add_parser("listen", help="phase 2 loop: wake word, record, transcribe, print")
    sub.add_parser("keys", help="store API keys in Windows Credential Manager")
    from .tools.cli import add_parser as add_tool_parser

    add_tool_parser(sub)
    args = parser.parse_args(argv)

    _setup_logging(args.verbose)

    if args.command == "keys":
        from .creds import setup_interactive

        setup_interactive()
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
    if args.command == "tool":
        from .tools.cli import run as run_tool

        return run_tool(cfg, args)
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
