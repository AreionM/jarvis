"""End-to-end checks for the desktop tile: layouts, menu, drag and dock, on the real Windows build.

Run from the repo root (Jarvis must be stopped; the tile runs alone, so no microphone or audio is touched):

    uv run python tile/e2e/layouts.py [--exe PATH] [--only a,b] [--keep-open]

How it works: the tile exe is started with WebView2 remote debugging switched on *only for this run*
(WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS), the page is driven over CDP, and the window is observed through Win32
(GetWindowRect, EnumWindows, SendInput, a real screen capture). The tile runs with its own LOCALAPPDATA and
WebView2 data folder under logs/tile-e2e, so the user's tile-settings.json and WebView2 profile stay untouched. Results: logs/tile-e2e/results.json, summary.md and PNGs (git-ignored).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
import traceback
from itertools import permutations
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import winapi as W  # noqa: E402
from cdp import CDP, connect_main  # noqa: E402

from jarvis.tilebus import TileBus  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "logs" / "tile-e2e"
PORT = 9229
LAYOUTS = ["full", "compact", "banner_top", "banner_bottom", "pill", "mini_pill"]
SIZES = {"full": (420, 800), "compact": (320, 170), "banner_top": (1192, 96), "banner_bottom": (1192, 96),
         "pill": (320, 44), "mini_pill": (140, 32)}
# The tile runs with its own LOCALAPPDATA (settings file) and WEBVIEW2_USER_DATA_FOLDER (WebView2 profile, which
# Tauri finds through the Windows known-folder API, not LOCALAPPDATA), so neither real one is touched.
SANDBOX = OUT / "localappdata"
SETTINGS = SANDBOX / "Jarvis" / "tile-settings.json"
RESULTS: list[dict] = []
MARGIN = 16  # geometry.rs MARGIN (logical)


def record(case: str, ok: bool | None, detail: str = "", **extra) -> None:
    status = "PASS" if ok else "MANUAL" if ok is None else "FAIL"
    RESULTS.append({"case": case, "status": status, "detail": detail, **extra})
    print(f"[{status}] {case}" + (f": {detail}" if detail else ""), flush=True)


class Tile:
    def __init__(self, exe: Path):
        self.exe = exe
        self.proc: subprocess.Popen | None = None
        self.cdp: CDP | None = None
        self.hwnd = 0
        self.console_errors: list[str] = []
        self.bus: TileBus | None = None

    # -- lifecycle ---------------------------------------------------------------------------
    def start(self) -> None:
        SANDBOX.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-port={PORT}", LOCALAPPDATA=str(SANDBOX),
                   WEBVIEW2_USER_DATA_FOLDER=str(SANDBOX / "webview2"))
        self.proc = subprocess.Popen([str(self.exe)], env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        assert self.proc.stdin
        # A stand-in for Jarvis: the real link code (jarvis/tilebus.py) with no microphone or audio behind it.
        self.bus = TileBus().start()
        for name in ("ping", "want_levels", "want_now_playing", "want_readout", "get_settings", "set_setting", "history",
                     "mute_listening", "talk_now", "media", "typed_command", "confirm_answer", "teach_alias", "volume"):
            self.bus.handle(name, lambda a: {})
        self.proc.stdin.write((self.bus.launch_line() + "\n").encode())
        self.proc.stdin.flush()
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                self.cdp = connect_main(PORT)
                break
            except Exception:
                time.sleep(0.3)
        else:
            raise RuntimeError("tile page never appeared on the debug port")
        self.cdp.call("Runtime.enable")
        self.cdp.call("Log.enable")
        self.cdp.call("Page.enable")
        # show it (Ctrl+Alt+T is Jarvis's; the shell shows the window itself when the link settles)
        for _ in range(60):
            ws = [w for w in W.windows_of(pid=self.proc.pid, visible_only=False) if W.info(w)["title"] == "Jarvis"]
            if ws:
                self.hwnd = ws[0]
                if W.u32.IsWindowVisible(self.hwnd):
                    break
            time.sleep(0.25)
        for _ in range(60):  # the page's bridge is injected a moment after the window exists
            try:
                if self.cdp.eval("!!(window.__TAURI__ && window.__TAURI__.core)"):
                    break
            except Exception:
                pass
            time.sleep(0.25)
        self.invoke("current_layout")
        self.bus.publish("state", state="listening", line='Say "hey Jarvis"')
        time.sleep(0.6)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.close()  # the tile exits when stdin closes
            except Exception:
                pass
            try:
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.kill()
        if self.bus:
            self.bus.close()
        self.cdp = None

    # -- helpers -----------------------------------------------------------------------------
    def invoke(self, cmd: str, **args):
        return self.cdp.eval(f"window.__TAURI__.core.invoke({json.dumps(cmd)}, {json.dumps(args)})")

    def set_layout(self, layout: str, wait: float = 0.35) -> None:
        self.invoke("set_layout", layout=layout)
        time.sleep(wait)

    def from_jarvis(self, layout: str, wait: float = 0.6) -> None:
        """A layout change that arrives from Jarvis (the `tile` event), not from the page."""
        self.bus.publish("tile", action="layout", layout=layout)
        time.sleep(wait)

    def info(self) -> dict:
        return W.info(self.hwnd)

    def layout(self) -> str:
        return self.invoke("current_layout")["layout"]

    def menus_in_page(self) -> int:
        return self.cdp.eval("document.querySelectorAll('.menu').length")

    def native_menus(self) -> list[int]:
        return W.windows_of(cls="#32768")

    def any_menu(self) -> bool:
        return self.menus_in_page() > 0 or bool(self.native_menus())

    def page_fit(self) -> dict:
        return self.cdp.eval("""({sw: document.documentElement.scrollWidth, sh: document.documentElement.scrollHeight,
            iw: innerWidth, ih: innerHeight, dpr: devicePixelRatio, bw: document.body.scrollWidth, bh: document.body.scrollHeight})""")

    def shot(self, name: str, pad: int = 0, whole_menu: bool = False) -> str:
        i = self.info()
        OUT.mkdir(parents=True, exist_ok=True)
        p = OUT / f"{name}.png"
        x, y, w, h = i["x"], i["y"], i["w"], i["h"]
        if whole_menu:
            for m in self.native_menus():
                mx, my, mw, mh = W.rect(m)
                x, y = min(x, mx), min(y, my)
                w, h = max(i["x"] + i["w"], mx + mw) - x, max(i["y"] + i["h"], my + mh) - y
        W.shot(str(p), x, y, w, h, pad)
        return str(p)

    def console(self) -> list[str]:
        out = []
        for e in self.cdp.drain():
            if e.get("method") == "Runtime.exceptionThrown":
                out.append("exception: " + json.dumps(e["params"]["exceptionDetails"].get("exception", {}).get("description", ""))[:200])
            elif e.get("method") == "Runtime.consoleAPICalled" and e["params"]["type"] in ("error", "assert"):
                out.append("console.error: " + " ".join(str(a.get("value", a.get("description", ""))) for a in e["params"]["args"])[:200])
            elif e.get("method") == "Log.entryAdded" and e["params"]["entry"]["level"] == "error":
                out.append("log.error: " + e["params"]["entry"]["text"][:200])
        self.console_errors += out
        return out


def monitor_of(i: dict, mons: list[dict]) -> dict:
    cx, cy = i["x"] + i["w"] // 2, i["y"] + i["h"] // 2
    for m in mons:
        x, y, w, h = m["bounds"]
        if x <= cx < x + w and y <= cy < y + h:
            return m
    return mons[0]


def inside(i: dict, box: tuple[int, int, int, int], slack: int = 0) -> bool:
    x, y, w, h = box
    return i["x"] >= x - slack and i["y"] >= y - slack and i["x"] + i["w"] <= x + w + slack and i["y"] + i["h"] <= y + h + slack


def expected(layout: str, mon: dict) -> tuple[int, int]:
    s = mon["dpi"] / 96
    w, h = SIZES[layout]
    ww, wh = mon["work"][2], mon["work"][3]
    if layout.startswith("banner"):
        return min(round(w * s), ww), min(round(h * s), wh)
    return min(round(w * s), ww - 2 * round(MARGIN * s)), min(round(h * s), wh - 2 * round(MARGIN * s))


# -- cases --------------------------------------------------------------------------------------

def case_layout_pairs(t: Tile) -> None:
    mons = W.monitors()
    bad: list[str] = []
    for a, b in permutations(LAYOUTS, 2):
        t.set_layout(a, 0.3)
        t.set_layout(b, 0.4)
        i = t.info()
        mon = monitor_of(i, mons)
        ew, eh = expected(b, mon)
        problems = []
        if t.layout() != b:
            problems.append(f"layout reports {t.layout()}")
        if abs(i["w"] - ew) > 1 or abs(i["h"] - eh) > 1:
            problems.append(f"size {i['w']}x{i['h']} want {ew}x{eh}")
        if not i["visible"]:
            problems.append("not visible")
        if not inside(i, mon["work"], slack=0 if not b.startswith("banner") else 0):
            problems.append(f"outside work area {mon['work']}: {i['x']},{i['y']} {i['w']}x{i['h']}")
        if t.any_menu():
            problems.append("a menu is open")
        f = t.page_fit()
        if f["sw"] > f["iw"] + 1 or f["sh"] > f["ih"] + 1:
            problems.append(f"content overflows: scroll {f['sw']}x{f['sh']} in {f['iw']}x{f['ih']}")
        if abs(f["iw"] * f["dpr"] - i["w"]) > 2 or abs(f["ih"] * f["dpr"] - i["h"]) > 2:
            problems.append(f"page {f['iw']}x{f['ih']}@{f['dpr']} does not match window {i['w']}x{i['h']}")
        if problems:
            bad.append(f"{a}->{b}: " + "; ".join(problems))
            t.shot(f"pair-{a}-to-{b}")
    record("A1 every layout pair: size, visibility, fit, no stale menu", not bad, f"{len(bad)} of 30 pairs failed" if bad else "30 pairs", failures=bad)


def case_no_flash(t: Tile) -> None:
    """Sample the window rect every ~8 ms around each switch: it must settle in at most two distinct rects."""
    bad = []
    for a, b in [("pill", "full"), ("full", "pill"), ("compact", "mini_pill"), ("mini_pill", "full"), ("full", "banner_top"), ("banner_top", "compact")]:
        t.set_layout(a, 0.5)
        seen: list[tuple] = []
        t.cdp.eval(f"window.__TAURI__.core.invoke('set_layout', {{layout: {json.dumps(b)}}})", await_promise=False)
        end = time.time() + 0.5
        while time.time() < end:
            r = W.rect(t.hwnd)
            if not seen or seen[-1] != r:
                seen.append(r)
            time.sleep(0.008)
        if len(seen) > 3:
            bad.append(f"{a}->{b}: {len(seen)} different rects {seen[:5]}")
    record("A1 no intermediate frames at odd sizes while switching", not bad, "; ".join(bad) if bad else "<=3 rects per switch", failures=bad)


def case_rapid(t: Tile) -> None:
    seq = ["pill", "full", "compact", "mini_pill", "banner_top", "full", "pill", "banner_bottom", "compact", "full"]
    t0 = time.time()
    for name in seq:
        t.cdp.eval(f"window.__TAURI__.core.invoke('set_layout', {{layout: {json.dumps(name)}}})", await_promise=False)
        time.sleep(0.2)
    time.sleep(0.6)
    i = t.info()
    mon = monitor_of(i, W.monitors())
    ew, eh = expected("full", mon)
    ok = t.layout() == "full" and abs(i["w"] - ew) <= 1 and abs(i["h"] - eh) <= 1 and i["visible"]
    record("A4 rapid switching (10 in 2 s) ends consistent", ok, f"{time.time()-t0:.1f}s, final {t.layout()} {i['w']}x{i['h']}, want {ew}x{eh}")


def case_anchor(t: Tile) -> None:
    mons = W.monitors()
    bad = []
    for corner in ("tr", "br", "bl"):
        t.set_layout("full", 0.3)
        i = t.info()
        mon = monitor_of(i, mons)
        wx, wy, ww, wh = mon["work"]
        nx = wx + ww - i["w"] - 12 if corner[1] == "r" else wx + 12
        ny = wy + wh - i["h"] - 12 if corner[0] == "b" else wy + 12
        W.u32.SetWindowPos(t.hwnd, 0, nx, ny, 0, 0, 0x0001 | 0x0004 | 0x0010)  # NOSIZE | NOZORDER | NOACTIVATE
        time.sleep(0.5)
        for target in ("pill", "compact", "mini_pill", "full"):
            t.set_layout(target, 0.4)
            j = t.info()
            if not inside(j, mon["work"]):
                bad.append(f"{corner} full->{target}: {j['x']},{j['y']} {j['w']}x{j['h']} outside work {mon['work']}")
    record("A2 anchoring keeps the tile inside the work area from each corner", not bad, "; ".join(bad[:4]) if bad else "ok", failures=bad)


def case_menu(t: Tile) -> None:
    mons = W.monitors()
    bad: list[str] = []
    for layout in ("full", "compact", "pill", "mini_pill", "banner_top"):
        t.set_layout(layout, 0.5)
        i = t.info()
        cx, cy = i["x"] + i["w"] // 2, i["y"] + i["h"] // 2
        W.click(cx, cy, right=True)
        time.sleep(0.6)
        native = t.native_menus()
        inpage = t.menus_in_page()
        t.shot(f"menu-open-{layout}", pad=40, whole_menu=True)
        if not native and not inpage:
            bad.append(f"{layout}: right-click showed no menu")
            continue
        if native:
            mx, my, mw, mh = W.rect(native[0])
            mon = monitor_of(i, mons)
            if not inside({"x": mx, "y": my, "w": mw, "h": mh}, mon["bounds"]):
                bad.append(f"{layout}: native menu off screen {mx},{my} {mw}x{mh}")
        else:
            r = t.cdp.eval("(()=>{const r=document.querySelector('.menu').getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height,iw:innerWidth,ih:innerHeight}})()")
            if r["x"] < 0 or r["y"] < 0 or r["x"] + r["w"] > r["iw"] + 1 or r["y"] + r["h"] > r["ih"] + 1:
                bad.append(f"{layout}: in-page menu clipped {r}")
        # Escape closes it
        W.key("esc")
        time.sleep(0.4)
        if t.any_menu():
            bad.append(f"{layout}: Escape did not close the menu")
            W.click(5, 5)
            time.sleep(0.3)
    record("B5/B6 menu opens fully visible in every layout and Escape closes it", not bad, "; ".join(bad) if bad else "ok", failures=bad)


def case_menu_close_paths(t: Tile) -> None:
    bad = []
    t.set_layout("full", 0.5)
    i = t.info()
    cx, cy = i["x"] + i["w"] // 2, i["y"] + 100

    def open_menu():
        W.click(cx, cy, right=True)
        time.sleep(0.5)
        return t.any_menu()

    # click outside the tile (desktop corner)
    if open_menu():
        W.click(2, 2)
        time.sleep(0.4)
        if t.any_menu():
            bad.append("click outside did not close")
            W.key("esc")
            time.sleep(0.3)
    else:
        bad.append("menu did not open")
    # click inside the tile elsewhere
    if open_menu():
        W.click(i["x"] + 20, i["y"] + i["h"] - 20)
        time.sleep(0.4)
        if t.any_menu():
            bad.append("click inside tile did not close")
            W.key("esc")
            time.sleep(0.3)
    # second right-click replaces, never stacks
    if open_menu():
        W.click(cx, cy + 5, right=True)
        time.sleep(0.5)
        n = t.menus_in_page() + len(t.native_menus())
        if n > 1:
            bad.append(f"{n} menus stacked")
        W.key("esc")
        time.sleep(0.3)
        if t.any_menu():
            W.click(2, 2)
            time.sleep(0.3)
    # layout change from another source while open (set_layout over CDP)
    if open_menu():
        t.from_jarvis("compact", 0.8)
        if t.any_menu():
            bad.append("menu stayed open after a layout change")
            W.key("esc")
            time.sleep(0.3)
            if t.any_menu():
                W.click(2, 2)
    record("B6/B7 menu closes on outside click, inside click, layout change; never stacks", not bad, "; ".join(bad) if bad else "ok", failures=bad)


def case_menu_choice(t: Tile) -> None:
    """Pick 'Layout > Pill' with the keyboard in the real menu."""
    t.set_layout("full", 0.5)
    i = t.info()
    W.click(i["x"] + i["w"] // 2, i["y"] + 100, right=True)
    time.sleep(0.6)
    if not t.any_menu():
        record("B6 choosing a layout from the menu", False, "menu did not open")
        return
    if t.native_menus():
        W.key("down")  # Layout
        W.key("right")  # open submenu, first item (Full tile)
        for _ in range(6):
            W.key("down")  # Compact, Banner top, Banner bottom, Side left, Side right, Pill
        W.key("enter")
    else:
        t.cdp.eval("document.querySelectorAll('.menu .sub button')[4].click()")
    time.sleep(0.7)
    ok = t.layout() == "pill" and not t.any_menu()
    record("B6 choosing Layout > Pill closes the menu and applies it", ok, f"layout {t.layout()}, menu open: {t.any_menu()}")
    if t.any_menu():
        W.key("esc")


def header_point(t: Tile) -> tuple[int, int]:
    """A screen point on the tile that really starts a drag (a data-drag zone, not a button), found in the page."""
    i = t.info()
    sc = i["dpi"] / 96
    pt = t.cdp.eval("""(()=>{for(let y=6;y<innerHeight;y+=6){for(let x=Math.floor(innerWidth*0.15);x<innerWidth-10;x+=10){
      const e=document.elementFromPoint(x,y); if(e&&e.closest('[data-drag]')&&!e.closest('button,input,select,textarea,a,.logbox,.fix')) return [x,y];}} return null})()""")
    if not pt:
        raise RuntimeError("no draggable point found on the tile")
    return int(i["x"] + pt[0] * sc), int(i["y"] + pt[1] * sc)


def case_drag_dock(t: Tile) -> None:
    mons = W.monitors()
    bad: list[str] = []
    t.set_layout("compact", 0.5)
    for edge, want in (("top", "banner_top"), ("bottom", "banner_bottom")):
        t.set_layout("compact", 0.5)
        i = t.info()
        mon = monitor_of(i, mons)
        wx, wy, ww, wh = mon["work"]
        sx, sy = header_point(t)
        ty = wy + 2 if edge == "top" else wy + wh - 2
        W.drag(sx, sy, wx + ww // 2, ty, hold=True)
        time.sleep(0.4)
        pw = W.windows_of(cls="JarvisTileDockPreview")
        prev = bool(pw)
        if pw:
            px, py, pww, phh = W.rect(pw[0])
            want_w, want_h = expected(want, mon)
            if abs(pww - want_w) > 2 or abs(phh - want_h) > 2:
                bad.append(f"drag to {edge}: preview is {pww}x{phh}, the banner will be {want_w}x{want_h}")
            W.shot(str(OUT / f"drag-preview-{edge}.png"), px, py, pww, phh, 30)
        W.mouse_up()
        time.sleep(0.8)
        j = t.info()
        if t.layout() != want:
            bad.append(f"drag to {edge}: layout {t.layout()} (want {want}); preview shown: {prev}")
            continue
        if not prev:
            bad.append(f"drag to {edge}: no dock preview was shown")
        flush = (j["y"] == wy) if edge == "top" else (j["y"] + j["h"] == wy + wh)
        if not flush:
            bad.append(f"{edge} banner not flush with the work area: y={j['y']} h={j['h']} work={mon['work']}")
        # drag the banner away: returns to the last floating layout under the cursor
        sx, sy = header_point(t)
        W.drag(sx, sy, sx, wy + wh // 2)
        time.sleep(0.8)
        k = t.info()
        if t.layout().startswith("banner"):
            bad.append(f"{edge} banner dragged away stayed a banner ({t.layout()})")
        elif not (k["x"] <= sx <= k["x"] + k["w"] and k["y"] <= wy + wh // 2 <= k["y"] + k["h"]):
            bad.append(f"after undocking the tile is not under the cursor: {k['x']},{k['y']} {k['w']}x{k['h']} cursor {sx},{wy + wh // 2}")
        if not inside(k, mon["work"]):
            bad.append("after undocking the tile is outside the work area")
    record("C9 drag header to top/bottom edge docks with a preview; dragging a banner away undocks under the cursor", not bad, "; ".join(bad) if bad else "ok", failures=bad)


def case_header_only(t: Tile) -> None:
    """Buttons and the log still click; dragging from the log or a button does not move the tile."""
    bad: list[str] = []
    t.set_layout("full", 0.5)
    i = t.info()
    box = t.cdp.eval("(()=>{const r=document.querySelector('.logbox').getBoundingClientRect();return [r.x,r.y,r.width,r.height]})()")
    s = i["dpi"] / 96
    gx, gy = int(i["x"] + (box[0] + box[2] / 2) * s), int(i["y"] + (box[1] + box[3] / 2) * s)
    W.drag(gx, gy, gx - 150, gy - 100)
    time.sleep(0.5)
    j = t.info()
    if (j["x"], j["y"]) != (i["x"], i["y"]):
        bad.append(f"dragging the log moved the tile {(i['x'], i['y'])} -> {(j['x'], j['y'])}")
    sel = t.cdp.eval("getSelection().toString().length")
    if sel:
        bad.append(f"text got selected while dragging ({sel} chars)")
    record("C9 only the header drags; the log does not move the tile or select text", not bad, "; ".join(bad) if bad else "ok", failures=bad)


def case_memory(t: Tile) -> None:
    bad: list[str] = []
    mons = W.monitors()
    t.set_layout("compact", 0.5)
    i = t.info()
    mon = monitor_of(i, mons)
    wx, wy, ww, wh = mon["work"]
    spots = {"compact": (wx + 200, wy + 300), "pill": (wx + ww - 500, wy + wh - 200), "full": (wx + 60, wy + 40)}
    for layout, (x, y) in spots.items():
        t.set_layout(layout, 0.5)
        W.u32.SetWindowPos(t.hwnd, 0, x, y, 0, 0, 0x0001 | 0x0004 | 0x0010)
        time.sleep(0.6)
    # switch around and come back
    want = {}
    for layout in spots:
        t.set_layout(layout, 0.5)
        j = t.info()
        want[layout] = (j["x"], j["y"])
        if (j["x"], j["y"]) != spots[layout]:
            bad.append(f"{layout} came back at {(j['x'], j['y'])}, moved to {spots[layout]}")
    t.set_layout("compact", 0.5)
    # restart the tile: positions persist
    t.stop()
    time.sleep(1.0)
    t.start()
    for layout in spots:
        t.set_layout(layout, 0.5)
        j = t.info()
        if (j["x"], j["y"]) != spots[layout]:
            bad.append(f"after restart {layout} is at {(j['x'], j['y'])}, want {spots[layout]}")
    record("A3 each layout returns where it was, also after a tile restart", not bad, "; ".join(bad) if bad else "ok", failures=bad)


def case_gone_monitor(t: Tile) -> None:
    """A saved spot on a monitor that no longer exists falls back to a real screen."""
    t.stop()
    st = json.loads(SETTINGS.read_text(encoding="utf8"))
    st["layout"] = "compact"
    st["screen"] = "\\\\.\\DISPLAY99"
    st["positions"]["compact"] = {"monitor": "\\\\.\\DISPLAY99", "dx": 4000, "dy": 3000, "corner": "bottom_right"}
    SETTINGS.write_text(json.dumps(st), encoding="utf8")
    t.start()
    time.sleep(0.8)
    i = t.info()
    mon = monitor_of(i, W.monitors())
    record("A3 a saved position on a monitor that is gone falls back onto a real screen", inside(i, mon["work"]) and i["visible"], f"at {i['x']},{i['y']} {i['w']}x{i['h']}")


def case_corrupt_settings(t: Tile) -> None:
    t.stop()
    SETTINGS.write_text('{"layout": "nonsense", "positions": {"full": {"monitor": 5}}, "always_on_top":', encoding="utf8")
    t.start()
    time.sleep(0.6)
    i = t.info()
    record("E16 a corrupted settings file starts with defaults instead of failing", i["visible"] and t.layout() in LAYOUTS, f"layout {t.layout()}, visible {i['visible']}")
    SETTINGS.write_text(json.dumps({"layout": "full", "positions": {"full": {"monitor": "x", "dx": -999999, "dy": 99999999, "corner": "top_left"}}}), encoding="utf8")
    t.stop()
    t.start()
    time.sleep(0.6)
    i = t.info()
    mon = monitor_of(i, W.monitors())
    record("E16 out-of-range saved values are pulled back on screen", inside(i, mon["work"]), f"at {i['x']},{i['y']}")


def case_window_flags(t: Tile) -> None:
    i = t.info()
    bad = []
    if not i["topmost"]:
        bad.append("not topmost")
    if not i["toolwindow"]:
        bad.append("not a tool window (would show in Alt+Tab / taskbar)")
    if i["maximized"] or i["iconic"]:
        bad.append("maximized or minimized")
    t.set_layout("full", 0.4)
    x, y = header_point(t)
    for _ in range(2):  # double-click the header: must do nothing harmful
        W.click(x, y)
    time.sleep(0.5)
    j = t.info()
    if j["maximized"] or j["iconic"] or not j["visible"]:
        bad.append(f"double-click header left it {j}")
    W.key("win", "up")  # Win+Up must not maximize
    time.sleep(0.5)
    if t.info()["maximized"]:
        bad.append("Win+Up maximized the tile")
    record("C10/D11 topmost, tool window (no taskbar/Alt+Tab), cannot maximize or minimize", not bad, "; ".join(bad) if bad else "ok", failures=bad)


# -- free resize --------------------------------------------------------------------------------


def park(t: Tile, layout: str, dx: int = 0, dy: int = 0) -> dict:
    """Put the tile in `layout` at its preset size, away from the screen edges, so every drag has room."""
    t.set_layout(layout, 0.4)
    i = t.info()
    mon = monitor_of(i, W.monitors())
    s = i["dpi"] / 96
    pw, ph = round(SIZES[layout][0] * s), round(SIZES[layout][1] * s)
    wx, wy, ww, wh = mon["work"]
    x = wx + (ww - pw) // 2 + dx
    y = wy + (wh - ph) // 2 + dy
    W.u32.SetWindowPos(t.hwnd, 0, x, y, pw, ph, 0x0004 | 0x0010)  # NOZORDER | NOACTIVATE
    time.sleep(0.9)  # long enough for the shell to settle and save
    return t.info()


GRIP = 4  # px inside the edge: well within the 8 px grips

HANDLES = {  # name: (grabs left, right, top, bottom)
    "east": (0, 1, 0, 0), "west": (1, 0, 0, 0), "north": (0, 0, 1, 0), "south": (0, 0, 0, 1),
    "northeast": (0, 1, 1, 0), "northwest": (1, 0, 1, 0), "southeast": (0, 1, 0, 1), "southwest": (1, 0, 0, 1),
}


def grip_point(i: dict, handle: str) -> tuple[int, int]:
    lft, r, tp, b = HANDLES[handle]
    s = i["dpi"] / 96
    g = int(GRIP * s)
    x = i["x"] + g if lft else i["x"] + i["w"] - g if r else i["x"] + i["w"] // 2
    y = i["y"] + g if tp else i["y"] + i["h"] - g if b else i["y"] + i["h"] // 2
    return x, y


def case_resize_edges(t: Tile) -> None:
    """Every edge and corner, growing and shrinking: the grabbed edges follow the mouse, the others stay."""
    bad: list[str] = []
    for handle, (lft, r, tp, b) in HANDLES.items():
        for dx, dy in ((60, 45), (-50, -35)):
            i0 = park(t, "compact")
            gx, gy = grip_point(i0, handle)
            sx, sy = (1 if r else -1 if lft else 0), (1 if b else -1 if tp else 0)
            tx, ty = gx + sx * abs(dx) * (1 if dx > 0 else -1), gy + sy * abs(dy) * (1 if dy > 0 else -1)
            W.drag(gx, gy, tx, ty, steps=20)
            time.sleep(0.6)
            i1 = t.info()
            exp_dw = (tx - gx) * sx
            exp_dh = (ty - gy) * sy
            if abs((i1["w"] - i0["w"]) - exp_dw) > 3 or abs((i1["h"] - i0["h"]) - exp_dh) > 3:
                bad.append(f"{handle} {dx:+d},{dy:+d}: size {i0['w']}x{i0['h']} -> {i1['w']}x{i1['h']}, expected change {exp_dw},{exp_dh}")
            # the edges that were not grabbed stay put
            if not lft and abs(i1["x"] - i0["x"]) > 2:
                bad.append(f"{handle}: left edge moved {i0['x']} -> {i1['x']}")
            if not tp and abs(i1["y"] - i0["y"]) > 2:
                bad.append(f"{handle}: top edge moved {i0['y']} -> {i1['y']}")
            f = t.page_fit()
            if f["sw"] > f["iw"] + 1 or f["sh"] > f["ih"] + 1:
                bad.append(f"{handle} {dx:+d}: content overflows {f['sw']}x{f['sh']} in {f['iw']}x{f['ih']}")
            if t.any_menu():
                bad.append(f"{handle}: a menu appeared")
    record("R1 all 8 edges and corners resize with the real mouse, both ways, without moving the other edges", not bad, "; ".join(bad[:5]) if bad else "16 drags", failures=bad)


def case_resize_forms(t: Tile) -> None:
    """Walk the bottom edge across both thresholds up and down: one change per boundary, with hysteresis."""
    bad: list[str] = []
    i = park(t, "compact")
    s = i["dpi"] / 96
    gx, gy = grip_point(i, "south")
    h0 = i["h"]

    def walk(h_from: int, h_to: int) -> list[tuple[int, str]]:
        seen: list[tuple[int, str]] = []
        step = 3 if h_to > h_from else -3
        pts = [(gx, gy + (h - h0)) for h in range(h_from, h_to + step, step)]
        W.drag_path(pts[:1], hold=True)
        for p in pts[1:]:
            W.move(*p)
            time.sleep(0.03)
            j = t.info()
            seen.append((round(j["h"] / s), t.layout()))
        W.mouse_up()
        time.sleep(0.5)
        return seen

    up = walk(h0, int(520 * s))
    changes_up = [(h, lft) for (h, lft), (_, prev) in zip(up[1:], up[:-1], strict=False) if lft != prev]
    j = t.info()
    gx, gy = grip_point(j, "south")
    h0 = j["h"]
    down = walk(h0, int(60 * s))
    changes_down = [(h, lft) for (h, lft), (_, prev) in zip(down[1:], down[:-1], strict=False) if lft != prev]
    t.shot("resize-forms-end")
    if [lft for _, lft in changes_up] != ["full"]:
        bad.append(f"growing 170->520: changes {changes_up}")
    elif not 446 <= changes_up[0][0] <= 460:
        bad.append(f"compact->full at height {changes_up[0][0]}, expected about 450")
    if [lft for _, lft in changes_down] != ["compact", "pill"]:
        bad.append(f"shrinking 520->60: changes {changes_down}")
    else:
        if not 425 <= changes_down[0][0] <= 434:
            bad.append(f"full->compact at height {changes_down[0][0]}, expected about 430")
        if not 94 <= changes_down[1][0] <= 100:
            bad.append(f"compact->pill at height {changes_down[1][0]}, expected about 100")
    record("R2 the form follows the height with hysteresis (compact/full at ~450 up, ~430 down; pill at ~100)", not bad, "; ".join(bad) if bad else f"up {changes_up}, down {changes_down}", failures=bad)


def case_resize_width_forms(t: Tile) -> None:
    """Pill <-> mini pill by width."""
    bad = []
    i = park(t, "pill")
    s = i["dpi"] / 96
    gx, gy = grip_point(i, "east")
    w0 = i["w"]
    seen = []
    pts = [(gx - d, gy) for d in range(0, int(w0 - 120 * s), 4)]
    W.drag_path(pts[:1], hold=True)
    for p in pts[1:]:
        W.move(*p)
        time.sleep(0.03)
        seen.append((round(t.info()["w"] / s), t.layout()))
    W.mouse_up()
    time.sleep(0.5)
    ch = [(w, lft) for (w, lft), (_, pv) in zip(seen[1:], seen[:-1], strict=False) if lft != pv]
    if [lft for _, lft in ch] != ["mini_pill"] or not 216 <= ch[0][0] <= 232:
        bad.append(f"pill narrowing 320->140: changes {ch}")
    record("R2 pill becomes mini pill below about 220 wide", not bad, "; ".join(bad) if bad else str(ch), failures=bad)


def case_resize_snap(t: Tile) -> None:
    """Near a preset the size sticks (also while holding); Alt resizes freely."""
    bad = []
    i = park(t, "full")
    s = i["dpi"] / 96
    gx, gy = grip_point(i, "east")
    W.drag_path([(gx, gy), (gx + int(8 * s), gy)], hold=True)
    during = t.info()["w"]
    W.mouse_up()
    time.sleep(0.5)
    after = t.info()["w"]
    if abs(during - 420 * s) > 1 or abs(after - 420 * s) > 1:
        bad.append(f"+8 px near the 420 preset: during {during}, after {after} (expected {round(420 * s)})")
    i = park(t, "full")
    gx, gy = grip_point(i, "east")
    W.key_down("alt")
    W.drag_path([(gx, gy), (gx + int(8 * s), gy)])
    W.key_up("alt")
    time.sleep(0.5)
    free = t.info()["w"]
    if abs(free - (420 * s + 8 * s)) > 2:
        bad.append(f"with Alt the width should be free (428), got {free}")
    # away from any preset nothing snaps
    i = park(t, "full")
    gx, gy = grip_point(i, "east")
    W.drag(gx, gy, gx + int(40 * s), gy)
    time.sleep(0.5)
    w = t.info()["w"]
    if abs(w - 460 * s) > 2:
        bad.append(f"+40 px (no preset near) should give 460, got {w}")
    record("R3 sizes stick to presets within 12 px, Alt resizes freely, nothing snaps elsewhere", not bad, "; ".join(bad) if bad else "ok", failures=bad)


def case_resize_limits(t: Tile) -> None:
    bad = []
    mons = W.monitors()
    i = park(t, "compact")
    mon = monitor_of(i, mons)
    s = i["dpi"] / 96
    gx, gy = grip_point(i, "southeast")
    W.drag(gx, gy, gx + 3000, gy + 3000, steps=40)
    time.sleep(1.4)  # resize ends, then the tile is pulled back fully onto the screen
    j = t.info()
    max_w = min(900 * s, mon["work"][2] - 2 * 16 * s)
    max_h = min(1600 * s, mon["work"][3] - 2 * 16 * s)
    if j["w"] > max_w + 1 or j["h"] > max_h + 1:
        bad.append(f"grew past the limit: {j['w']}x{j['h']} (max {round(max_w)}x{round(max_h)})")
    if not inside(j, mon["bounds"]):
        bad.append(f"grew off the screen: {j}")
    gx, gy = grip_point(j, "southeast")
    W.drag(gx, gy, gx - 3000, gy - 3000, steps=40)
    time.sleep(0.6)
    k = t.info()
    if k["w"] < 140 * s - 1 or k["h"] < 32 * s - 1:
        bad.append(f"shrank below the mini pill: {k['w']}x{k['h']}")
    if k["w"] > 140 * s + 2 or k["h"] > 32 * s + 2:
        bad.append(f"shrinking all the way should stop at the minimum 140x32, got {k['w']}x{k['h']}")
    if t.layout() != "mini_pill":
        bad.append(f"at the minimum the form should be mini_pill, got {t.layout()}")
    record("R4 size is limited: mini pill at the smallest, work area (and 900x1600) at the largest", not bad, "; ".join(bad) if bad else f"max {j['w']}x{j['h']}, min {k['w']}x{k['h']}", failures=bad)


def case_resize_memory(t: Tile) -> None:
    bad = []
    i = park(t, "full")
    s = i["dpi"] / 96
    gx, gy = grip_point(i, "southeast")
    W.drag(gx, gy, gx + int(50 * s), gy - int(63 * s))  # 470 x 737: far from every preset
    time.sleep(1.0)
    a = t.info()
    t.set_layout("compact", 0.5)
    t.set_layout("full", 0.5)
    b = t.info()
    if (b["w"], b["h"]) != (a["w"], a["h"]):
        bad.append(f"full came back {b['w']}x{b['h']} after compact, was {a['w']}x{a['h']}")
    t.stop()
    time.sleep(1.0)
    t.start()
    t.set_layout("compact", 0.5)
    t.set_layout("full", 0.5)
    c = t.info()
    if (c["w"], c["h"]) != (a["w"], a["h"]):
        bad.append(f"after a restart full is {c['w']}x{c['h']}, was {a['w']}x{a['h']}")
    record("R5 each form's size is remembered (switching forms and after a restart)", not bad, "; ".join(bad) if bad else f"{a['w']}x{a['h']}", failures=bad)


def case_size_buttons(t: Tile) -> None:
    bad = []

    def press(label_start: str) -> str | None:
        r = t.cdp.eval("""(p=>{const b=[...document.querySelectorAll('button')].find(e=>(e.getAttribute('aria-label')||'').startsWith(p)); if(!b) return null; const r=b.getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2,label:b.getAttribute('aria-label')}})(""" + json.dumps(label_start) + ")")
        if not r:
            return None
        i = t.info()
        sc = i["dpi"] / 96
        W.click(int(i["x"] + r["x"] * sc), int(i["y"] + r["y"] * sc))
        time.sleep(0.6)
        return r["label"]

    t.set_layout("full", 0.5)
    walk_down = [("full", "compact", "Smaller: compact"), ("compact", "pill", "Smaller: pill"), ("pill", "mini_pill", "Smaller: mini pill")]
    for frm, to, label in walk_down:
        got = press("Smaller")
        if got != label or t.layout() != to:
            bad.append(f"{frm}: Smaller button label {got!r}, layout {t.layout()} (want {label!r} -> {to})")
    walk_up = [("mini_pill", "pill", "Larger: pill"), ("pill", "compact", "Larger: compact"), ("compact", "full", "Larger: full tile")]
    t.set_layout("mini_pill", 0.5)
    # the mini pill has no buttons: double-click goes to full and back
    i = t.info()
    W.double_click(i["x"] + i["w"] // 2, i["y"] + i["h"] // 2)
    time.sleep(0.7)
    if t.layout() != "full":
        bad.append(f"double-click on the mini pill gave {t.layout()}, expected full")
    i = t.info()
    gx, gy = header_point(t)
    W.double_click(gx, gy)
    time.sleep(0.7)
    if t.layout() != "mini_pill":
        bad.append(f"double-click on the full header should go back to mini_pill, got {t.layout()}")
    t.set_layout("pill", 0.5)
    for frm, to, label in walk_up[1:]:
        got = press("Larger")
        if got != label or t.layout() != to:
            bad.append(f"{frm}: Larger button label {got!r}, layout {t.layout()} (want {label!r} -> {to})")
    record("R6 smaller/larger buttons step one form and name their target; double-click toggles full", not bad, "; ".join(bad) if bad else "ok", failures=bad)


def case_resources(t: Tile) -> None:
    """CPU while idle, while dragging, and no growth after 100 layout switches and 30 menu opens."""
    bad: list[str] = []
    pids = lambda: W.process_tree(t.proc.pid)  # noqa: E731

    def cpu_pct(seconds: float, action=None) -> float:
        c0, _ = W.usage(pids())
        t0 = time.time()
        if action:
            action()
        rest = seconds - (time.time() - t0)
        if rest > 0:
            time.sleep(rest)
        c1, _ = W.usage(pids())
        return 100 * (c1 - c0) / (time.time() - t0)

    def heap_mb() -> float:
        t.cdp.call("HeapProfiler.collectGarbage")
        return t.cdp.call("Runtime.getHeapUsage")["usedSize"] / 1048576

    park(t, "full")
    time.sleep(2)
    idle0 = cpu_pct(4)
    heap0 = heap_mb()
    _, mem0 = W.usage(pids())
    order = ["pill", "full", "compact", "mini_pill", "full", "banner_top", "compact", "banner_bottom", "pill", "full"]
    for n in range(100):
        t.cdp.eval(f"window.__TAURI__.core.invoke('set_layout', {{layout: {json.dumps(order[n % len(order)])}}})", await_promise=False)
        time.sleep(0.12)
    park(t, "full")
    for _n in range(30):
        i = t.info()
        W.click(i["x"] + i["w"] // 2, i["y"] + i["h"] // 2, right=True)
        time.sleep(0.5)
        W.key("esc")
        time.sleep(0.25)
    time.sleep(6)  # let WebView2 trim and settle
    idle1 = min(cpu_pct(4), cpu_pct(4))  # best of two quiet windows: a stray background task is not a leak
    heap1 = heap_mb()
    _, mem1 = W.usage(pids())
    i = park(t, "full")
    gx, gy = grip_point(i, "southeast")
    pts = [(gx + int(120 * math.sin(k / 6)), gy + int(100 * math.sin(k / 9))) for k in range(150)]
    drag_cpu = cpu_pct(4.5, lambda: W.drag_path(pts, step_s=0.03))
    if idle1 > 2.0:
        bad.append(f"idle CPU {idle1:.1f}% of a core after the switches (budget 2%)")
    if heap1 - heap0 > 3.0:
        bad.append(f"JS heap grew {heap1 - heap0:.1f} MB (budget 3 MB)")
    if mem1 - mem0 > 80:
        bad.append(f"working set grew {mem1 - mem0:.0f} MB (budget 80 MB)")
    if drag_cpu > 60:
        bad.append(f"CPU while resizing {drag_cpu:.0f}% of a core (budget 60%)")
    record("E17 no growth after 100 switches and 30 menu opens; idle CPU near zero", not bad,
           "; ".join(bad) if bad else f"idle {idle0:.1f}% -> {idle1:.1f}%, heap {heap0:.1f} -> {heap1:.1f} MB, memory {mem0:.0f} -> {mem1:.0f} MB, resizing {drag_cpu:.0f}%",
           failures=bad)


def case_aero_snap(t: Tile) -> None:
    """Windows' snapping (Win+Left/Right, dragging against a screen edge, Win+Up/Down) must never take the tile."""
    bad: list[str] = []
    mons = W.monitors()
    i = park(t, "compact")
    mon = monitor_of(i, mons)
    # focus the tile (click an empty part of it), then the snap shortcuts
    gx, gy = header_point(t)
    W.click(gx, gy)
    time.sleep(0.4)
    for combo in (("win", "left"), ("win", "right"), ("win", "up"), ("win", "down")):
        W.key(*combo)
        time.sleep(0.7)
        j = t.info()
        if (j["x"], j["y"], j["w"], j["h"]) != (i["x"], i["y"], i["w"], i["h"]):
            bad.append(f"{'+'.join(combo)} changed the tile {(i['x'], i['y'], i['w'], i['h'])} -> {(j['x'], j['y'], j['w'], j['h'])}")
            i = park(t, "compact")
            W.click(*header_point(t))
            time.sleep(0.3)
    # dragging against the left, right and top screen edges
    bx, by, bw, bh = mon["bounds"]
    for name, (tx, ty) in {"left edge": (bx, by + bh // 2), "right edge": (bx + bw - 1, by + bh // 2)}.items():
        i = park(t, "compact")
        sx, sy = header_point(t)
        W.drag(sx, sy, tx, ty, steps=30)
        time.sleep(0.9)
        j = t.info()
        if t.layout().startswith("side_"):
            continue  # the tile's own side dock (a 132 px strip), not Windows' snapping
        if (j["w"], j["h"]) != (i["w"], i["h"]):
            bad.append(f"dragging to the {name} resized the tile {i['w']}x{i['h']} -> {j['w']}x{j['h']} (snapped?)")
        if j["maximized"]:
            bad.append(f"dragging to the {name} maximized it")
    record("C10 Aero Snap never takes the tile (Win+arrows, drag against the left/right edge)", not bad, "; ".join(bad) if bad else "ok", failures=bad)


def case_quick_click_grip(t: Tile) -> None:
    """A quick click on a grip, then moving the mouse, must not leave the tile following the cursor."""
    bad: list[str] = []
    for handle in ("east", "southeast", "north"):
        i = park(t, "compact")
        gx, gy = grip_point(i, handle)
        for _ in range(5):
            W.click(gx, gy)  # press and release at once
            time.sleep(0.05)
        W.move(gx + 120, gy + 90)
        time.sleep(0.2)
        W.move(gx + 200, gy + 150)
        time.sleep(0.6)
        j = t.info()
        if (j["x"], j["y"], j["w"], j["h"]) != (i["x"], i["y"], i["w"], i["h"]):
            bad.append(f"{handle}: quick clicks then moving changed the tile {(i['w'], i['h'])} -> {(j['w'], j['h'])}")
            W.click(5, 5)
    record("R7 a quick click on a grip does not start a resize that follows the mouse", not bad, "; ".join(bad) if bad else "ok", failures=bad)


def case_monitor_clamp_free(t: Tile) -> None:
    """The shell may place the tile at any size: the user-resize limits are not applied to its own set_rect."""
    bad: list[str] = []
    for layout in ("full", "pill", "mini_pill", "compact"):
        park(t, layout)  # sets (and remembers) the preset size for each form
    t.set_layout("compact", 0.6)
    # shrink the full tile via the shell and check it reached exactly the preset (no stale limit squashing it)
    for layout in ("mini_pill", "full", "banner_top", "pill", "full"):
        t.set_layout(layout, 0.6)
        j = t.info()
        mon = monitor_of(j, W.monitors())
        ew, eh = expected(layout, mon)
        if abs(j["w"] - ew) > 1 or abs(j["h"] - eh) > 1:
            bad.append(f"{layout}: {j['w']}x{j['h']}, expected {ew}x{eh}")
    record("A1 the shell's own placement is not squashed by the user-resize limits", not bad, "; ".join(bad) if bad else "ok", failures=bad)


def case_console_clean(t: Tile) -> None:
    t.console()
    record("E19 no JS errors during the run", not t.console_errors, "; ".join(t.console_errors[:3]) if t.console_errors else "no errors", errors=t.console_errors[:20])


CASES = {
    "pairs": case_layout_pairs, "flash": case_no_flash, "rapid": case_rapid, "anchor": case_anchor,
    "menu": case_menu, "menuclose": case_menu_close_paths, "menuchoice": case_menu_choice,
    "drag": case_drag_dock, "headeronly": case_header_only, "flags": case_window_flags,
    "redges": case_resize_edges, "rforms": case_resize_forms, "rwidth": case_resize_width_forms,
    "rsnap": case_resize_snap, "rlimits": case_resize_limits, "rmemory": case_resize_memory, "rbuttons": case_size_buttons,
    "snap": case_aero_snap, "quickgrip": case_quick_click_grip, "shellsize": case_monitor_clamp_free,
    "resources": case_resources,
    "memory": case_memory, "gonemonitor": case_gone_monitor, "corrupt": case_corrupt_settings,
}


def stop_jarvis() -> None:
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match '-m jarvis|jarvis-tile' -and $_.Name -match 'pythonw?|jarvis-tile' } | ForEach-Object { $_.ProcessId }"],
                         capture_output=True, text=True).stdout.split()
    if out:
        sys.exit("Jarvis (or a tile) is running; stop it first (pids " + ", ".join(out) + ").")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=str(ROOT / "tile" / "src-tauri" / "target" / "release" / "jarvis-tile.exe"))
    ap.add_argument("--only", default="")
    ap.add_argument("--keep-open", action="store_true")
    a = ap.parse_args()
    stop_jarvis()
    OUT.mkdir(parents=True, exist_ok=True)
    if SETTINGS.exists():
        SETTINGS.unlink()  # every run starts from the defaults
    t = Tile(Path(a.exe))
    try:
        t.start()
        names = [n for n in a.only.split(",") if n] or list(CASES)
        for n in names:
            try:
                CASES[n](t)
            except Exception as e:
                record(n, False, f"harness error: {e}", trace=traceback.format_exc()[-800:])
            t.console()
        case_console_clean(t)
    finally:
        if not a.keep_open:
            t.stop()

    (OUT / "results.json").write_text(json.dumps(RESULTS, indent=1), encoding="utf8")
    lines = [f"# Tile e2e results ({time.strftime('%Y-%m-%d %H:%M')})", ""]
    lines += [f"- **{r['status']}** {r['case']}: {r['detail']}" for r in RESULTS]
    (OUT / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf8")
    return 0 if all(r["status"] != "FAIL" for r in RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
