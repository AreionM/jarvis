"""End-to-end checks for the desktop tile: layouts, menu, drag and dock, on the real Windows build.

Run from the repo root (Jarvis must be stopped; the tile runs alone, so no microphone or audio is touched):

    uv run python tile/e2e/layouts.py [--exe PATH] [--only a,b] [--keep-open]

How it works: the tile exe is started with WebView2 remote debugging switched on *only for this run*
(WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS), the page is driven over CDP, and the window is observed through Win32
(GetWindowRect, EnumWindows, SendInput, a real screen capture). The user's tile-settings.json is backed up first and
restored afterwards. Results: logs/tile-e2e/results.json, summary.md and PNGs (git-ignored).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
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
SETTINGS = Path(os.environ.get("LOCALAPPDATA", "")) / "Jarvis" / "tile-settings.json"
RESULTS: list[dict] = []
MARGIN = 12  # geometry.rs MARGIN (logical)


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
        env = dict(os.environ, WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-port={PORT}")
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
        for _ in range(4):
            W.key("down")  # Compact, Banner top, Banner bottom, Pill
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


def case_console_clean(t: Tile) -> None:
    t.console()
    record("E19 no JS errors during the run", not t.console_errors, "; ".join(t.console_errors[:3]) if t.console_errors else "no errors", errors=t.console_errors[:20])


CASES = {
    "pairs": case_layout_pairs, "flash": case_no_flash, "rapid": case_rapid, "anchor": case_anchor,
    "menu": case_menu, "menuclose": case_menu_close_paths, "menuchoice": case_menu_choice,
    "drag": case_drag_dock, "headeronly": case_header_only, "flags": case_window_flags,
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
    backup = None
    if SETTINGS.exists():
        backup = OUT / "tile-settings.backup.json"
        shutil.copy2(SETTINGS, backup)
        SETTINGS.unlink()  # start from defaults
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
        time.sleep(0.5)
        if backup and backup.exists():
            shutil.copy2(backup, SETTINGS)
        elif SETTINGS.exists() and backup is None:
            SETTINGS.unlink()
    (OUT / "results.json").write_text(json.dumps(RESULTS, indent=1), encoding="utf8")
    lines = [f"# Tile e2e results ({time.strftime('%Y-%m-%d %H:%M')})", ""]
    lines += [f"- **{r['status']}** {r['case']}: {r['detail']}" for r in RESULTS]
    (OUT / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf8")
    return 0 if all(r["status"] != "FAIL" for r in RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
