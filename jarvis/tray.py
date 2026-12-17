"""Tray icon: shows listening / muted / working / asleep; menu to mute, talk, quit."""

from __future__ import annotations

import logging
import threading

from .config import Config
from .voiceloop import VoiceLoop

log = logging.getLogger(__name__)

COLOURS = {
    "starting": (128, 128, 128),
    "listening": (46, 204, 113),
    "working": (241, 196, 15),
    "muted": (149, 165, 166),
    "asleep": (52, 152, 219),
    "stopped": (90, 90, 90),
    "error": (231, 76, 60),
}
LABELS = {
    "starting": "starting up",
    "listening": "listening",
    "working": "working",
    "muted": "not listening (muted)",
    "asleep": "asleep",
    "stopped": "stopped",
    "error": "stopped after an error (see logs/jarvis.log)",
}


def icon_image(state: str, size: int = 64):
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((4, 4, size - 4, size - 4), fill=COLOURS.get(state, COLOURS["error"]) + (255,))
    if state == "muted":
        d.line((14, 14, size - 14, size - 14), fill=(255, 255, 255, 255), width=6)
    return img


def run_tray(cfg: Config) -> int:
    """Returns the exit code: 0 after Quit, 1 if the voice loop died (the watchdog then restarts us)."""
    import pystray

    icon = pystray.Icon("jarvis", icon_image("starting"), "Jarvis: starting up")

    def on_state(state: str) -> None:
        icon.icon = icon_image(state)
        icon.title = f"Jarvis: {LABELS.get(state, state)}"

    loop = VoiceLoop(cfg, out=lambda msg: log.info(msg.strip()), on_state=on_state)

    crashed = threading.Event()

    def worker() -> None:
        try:
            loop.run()
        except Exception:
            log.exception("Voice loop stopped")
            on_state("error")
            crashed.set()
            icon.stop()

    def quit_(icon_, item) -> None:
        loop.stop.set()
        icon_.stop()

    icon.menu = pystray.Menu(
        pystray.MenuItem(lambda item: f"Jarvis: {LABELS.get(loop.state, loop.state)}", None, enabled=False),
        pystray.MenuItem("Mute listening", lambda i, it: loop.toggle_mute(), checked=lambda it: loop.listening_muted),
        pystray.MenuItem("Talk now", lambda i, it: loop.talk_now()),
        pystray.MenuItem("Quit", quit_),
    )

    from .hotkeys import start_hotkeys

    start_hotkeys(cfg, loop)
    threading.Thread(target=worker, name="voice-loop", daemon=True).start()
    icon.run()
    return 1 if crashed.is_set() else 0
