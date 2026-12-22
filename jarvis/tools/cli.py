"""`uv run jarvis tool ...`: run each tool by hand, without voice."""

from __future__ import annotations

import argparse

from ..config import Config
from . import Toolbox
from .base import Result, ToolError


def add_parser(sub: argparse._SubParsersAction) -> None:
    tool = sub.add_parser("tool", help="run one tool by hand (steam, media, spotify, vm, app)")
    groups = tool.add_subparsers(dest="group", required=True)

    steam = groups.add_parser("steam", help="installed Steam games").add_subparsers(dest="action", required=True)
    steam.add_parser("list", help="list installed games and their app IDs")
    p = steam.add_parser("launch", help="launch a game by (rough) name")
    p.add_argument("name")
    p = steam.add_parser("find", help="show which game a name matches, without launching")
    p.add_argument("name")

    p = groups.add_parser("media", help="media keys")
    p.add_argument("action", choices=["play", "pause", "next", "previous"])

    sp = groups.add_parser("spotify", help="Spotify").add_subparsers(dest="action", required=True)
    sp.add_parser("login", help="sign in to Spotify (opens the browser once)")
    sp.add_parser("logout", help="forget the Spotify sign-in")
    sp.add_parser("devices", help="list Spotify devices")
    sp.add_parser("playlists", help="list your playlists")
    sp.add_parser("now", help="what's playing")
    p = sp.add_parser("play", help="play a playlist")
    p.add_argument("name")
    p.add_argument("--in-order", action="store_true", help="don't shuffle")
    p = sp.add_parser("search", help="search Spotify and play (or --queue) the best match")
    p.add_argument("query")
    p.add_argument("--kind", default="any", choices=["any", "track", "artist", "album", "playlist"])
    p.add_argument("--shuffle", action="store_true")
    p.add_argument("--queue", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="only show what it would pick")
    p = sp.add_parser("mine", help="play your liked songs, top songs or recent plays")
    p.add_argument("source", choices=["liked", "top", "recent"])
    p = sp.add_parser("stats", help="your recent plays, top artists or top songs")
    p.add_argument("kind", choices=["recent", "top_artists", "top_tracks"])
    p.add_argument("--period", default="month", choices=["month", "half_year", "all_time"])

    vm = groups.add_parser("vm", help="Voicemeeter").add_subparsers(dest="action", required=True)
    vm.add_parser("status", help="show gain and mute for each configured channel")
    p = vm.add_parser("volume", help="change or set a volume in dB")
    p.add_argument("target")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--change", type=float, help="add this many dB (negative is quieter)")
    g.add_argument("--level", type=float, help="set to this many dB")
    p = vm.add_parser("mute", help="mute or unmute a channel")
    p.add_argument("target")
    p.add_argument("state", choices=["on", "off"])
    p = vm.add_parser("output", help="speakers, headphones or both")
    p.add_argument("where", choices=["speakers", "headphones", "both"])

    p = groups.add_parser("idea", help="save a feature idea to the Todoist project 'Jarvis ideas'")
    p.add_argument("text")

    p = groups.add_parser("web", help="look something up on the web and print the answer (costs about 1 cent)")
    p.add_argument("question")
    p = groups.add_parser("check", help="look without acting: is it on Spotify, installed, in my apps")
    p.add_argument("subject", choices=["spotify", "steam_game", "app"])
    p.add_argument("query")
    hi = groups.add_parser("history", help="the questions Jarvis has noted").add_subparsers(dest="action", required=True)
    hi.add_parser("list", help="show them")
    hi.add_parser("clear", help="wipe them")

    ap = groups.add_parser("app", help="whitelisted apps").add_subparsers(dest="action", required=True)
    ap.add_parser("list", help="list the apps in config.toml")
    p = ap.add_parser("open")
    p.add_argument("name")
    p = ap.add_parser("close")
    p.add_argument("name")
    p.add_argument("--yes", action="store_true", help="don't ask for confirmation")


def _show(r: Result) -> int:
    print(("" if r.ok else "FAILED: ") + r.message)
    return 0 if r.ok else 1


def run(cfg: Config, args: argparse.Namespace, box: Toolbox | None = None) -> int:
    box = box or Toolbox(cfg)
    try:
        if args.group == "steam":
            if args.action == "list":
                for g in box.steam.games():
                    print(f"{g.app_id:>9}  {g.name}")
                print(f"\n{len(box.steam.games())} games in {box.steam.steam_dir}")
                return 0
            if args.action == "find":
                g = box.steam.find(args.name)
                print(f"{args.name!r} -> {g.name} (app {g.app_id})")
                return 0
            return _show(box.run("launch_game", {"name": args.name}))

        if args.group == "media":
            return _show(box.run("media", {"action": args.action}))

        if args.group == "spotify":
            sp = box.spotify
            if args.action == "login":
                sp.login()
                print("Spotify connected. The sign-in is saved in Windows Credential Manager.")
                return 0
            if args.action == "logout":
                sp.logout()
                print("Spotify sign-in removed.")
                return 0
            if args.action == "devices":
                for d in sp.devices():
                    print(f"{d['name']}  ({d['type']}){'  <- active' if d.get('is_active') else ''}")
                return 0
            if args.action == "playlists":
                for name, pid in sorted(sp.my_playlists().items(), key=lambda kv: kv[0].lower()):
                    print(f"{pid}  {name}")
                return 0
            if args.action == "now":
                return _show(box.run("now_playing"))
            if args.action == "search":
                if args.dry_run:
                    hit = sp.search(args.query, args.kind)
                    print(f"{hit['type']}: {hit['name']}" + (f" by {hit['by']}" if hit["by"] else "") + f"  ({hit['uri']})")
                    return 0
                return _show(box.run("play_music", {"query": args.query, "kind": args.kind,
                                                    "shuffle": args.shuffle, "queue": args.queue}))
            if args.action == "mine":
                return _show(box.run("play_my_music", {"source": args.source, "shuffle": True}))
            if args.action == "stats":
                return _show(box.run("my_listening", {"kind": args.kind, "period": args.period}))
            return _show(box.run("play_playlist", {"name": args.name, "shuffle": not args.in_order}))

        if args.group == "vm":
            if args.action == "status":
                for name, s in box.voicemeeter.status().items():
                    print(f"{name:<11} {s['channel']:<9} {s['gain_db']:>6.1f} dB{'  MUTED' if s['muted'] else ''}")
                return 0
            if args.action == "volume":
                mode, db = ("change", args.change) if args.change is not None else ("level", args.level)
                return _show(box.run("set_volume", {"target": args.target, "mode": mode, "db": db}))
            if args.action == "mute":
                return _show(box.run("mute", {"target": args.target, "on": args.state == "on"}))
            return _show(box.run("output", {"where": args.where}))

        if args.group == "web":
            return _show(box.run("look_up", {"question": args.question}))

        if args.group == "check":
            return _show(box.run("check", {"subject": args.subject, "query": args.query}))

        if args.group == "history":
            if args.action == "clear":
                print(f"Forgot {box.history.clear()} questions.")
                return 0
            for e in box.history.entries():
                print(f"{e['at']}  {e['asked']}\n    -> {e['answered']}")
            return 0

        if args.group == "idea":
            return _show(box.run("feature_idea", {"idea": args.text}))

        if args.group == "app":
            if args.action == "list":
                for a in box.apps.apps.values():
                    print(f"{a.name:<12} {a.command}  (runs as {a.process or '?'})")
                return 0
            if args.action == "open":
                return _show(box.run("open_app", {"name": args.name}))
            r = box.run("close_app", {"name": args.name, "confirmed": args.yes})
            if r.needs_confirmation:
                if input(f"{r.message} [y/N] ").strip().lower() not in ("y", "yes"):
                    print("Left it open.")
                    return 0
                r = box.run("close_app", {"name": args.name, "confirmed": True})
            return _show(r)
    except ToolError as e:
        print(f"FAILED: {e}")
        return 1
    return 2
