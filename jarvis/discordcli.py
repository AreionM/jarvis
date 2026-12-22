"""`jarvis discord login | status | watch`."""

from __future__ import annotations

import sys
import time

from .config import Config
from .discordlink import DiscordLink, login, setup_state
from .discordrpc import RpcError
from .tools.base import ToolError


def run(cfg: Config, action: str) -> int:
    d = cfg.discord
    for stream in (sys.stdout, sys.stderr):  # channel names can hold any character; the console is often cp1252
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if action == "login":
        print("Open the Discord app first. A box will appear in it asking to allow Jarvis: press Authorize.")
        try:
            who = login(d)
        except (ToolError, RpcError) as e:
            print(f"Sign-in failed: {e}")
            return 1
        print(f"Signed in as {who}. Next: set enabled = true under [discord] in config.toml.")
        return 0
    state = setup_state()
    print(f"Enabled in config.toml: {'yes' if d.enabled else 'no'}")
    print("Keys and sign-in: " + ("all there" if state.ready else "missing " + ", ".join(state.missing)))
    print(f"Servers watched: {', '.join(d.watch_servers) or 'none'}; extra channels: {len(d.watch_channels)}")
    if action == "status" or not state.ready:
        return 0 if state.ready else 1
    # watch: connect for real and print what arrives (counts and channel names, never message text)
    link = DiscordLink(d, notify=lambda kind, **data: print("  tile notice:", data.get("title")))
    link.start()
    deadline = time.time() + 60
    while time.time() < deadline:
        time.sleep(5)
        s = link.status()
        print(f"  connected={s['connected']} me={s['me']!r} in_call={bool(s['in_call'])} rooms={s['rooms']} "
              f"voice_events_seen={s['saw_voice_events']} watching={s['watch_count']} messages={s['messages_kept']} "
              f"subscribe_errors={s['subscribe_errors']} {s['last_error']}")
    link.close()
    return 0
