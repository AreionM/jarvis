"""Dock check on the real screens: side dock and banner top on every monitor (shell and real drag), with rects
against each monitor's work area. Jarvis must be stopped. Output and screenshots: logs/tile-e2e/ (git-ignored)."""
import json

# ruff: noqa: E702, F841, E401
import sys
import time

sys.path.insert(0, "tile/e2e")
from pathlib import Path

import layouts as L
import winapi as W

t = L.Tile(Path("tile/src-tauri/target/release/jarvis-tile.exe"))
L.SETTINGS.unlink(missing_ok=True)
t.start()
OUT = L.OUT
res = []

def rec(name, ok, detail):
    res.append((name, ok, detail)); print(("PASS " if ok else "FAIL ") + name + ": " + detail, flush=True)

def move_to(mon, layout="compact"):
    t.set_layout(layout, 0.5)
    i = t.info(); s = i["dpi"] / 96
    wx, wy, ww, wh = mon["work"]
    W.u32.SetWindowPos(t.hwnd, 0, wx + (ww - i["w"]) // 2, wy + (wh - i["h"]) // 2, 0, 0, 0x0001 | 0x0004 | 0x0010)
    time.sleep(0.8)
    return t.info()

def status_visible():
    return t.cdp.eval("""(()=>{const e=[...document.querySelectorAll('*')].find(x=>x.children.length==0&&/JARVIS \\/\\/ STATUS/.test(x.textContent||''));
      if(!e) return null; const r=e.getBoundingClientRect(); return {top:r.top,left:r.left,bottom:r.bottom,right:r.right,ih:innerHeight,iw:innerWidth}})()""")

mons = W.monitors()
print(json.dumps(mons))
for m in mons:
    tag = m["name"].split("\\")[-1]
    wx, wy, ww, wh = m["work"]; s = m["dpi"] / 96
    ew = round(132 * s); eh = min(round(760 * s), round(wh * 0.6))
    for side in ("left", "right"):
        want = f"side_{side}"
        for how in ("shell", "drag"):
            move_to(m)
            if how == "shell":
                t.set_layout(want, 0.9)
            else:
                sx, sy = L.header_point(t)
                cx = wx + 2 if side == "left" else wx + ww - 1 - 2
                # the screen edge may be a seam: use the bounds edge when the work edge is the same
                W.drag(sx, sy, cx, wy + wh // 2, steps=40)
                time.sleep(1.0)
            j = t.info()
            ex = wx if side == "left" else wx + ww - ew
            ey = wy + (wh - eh) // 2
            ok = t.layout() == want and abs(j["w"] - ew) <= 1 and abs(j["h"] - eh) <= 1 and abs(j["x"] - ex) <= 1 and abs(j["y"] - ey) <= 1
            shot = OUT / f"dock-{tag}-{want}-{how}.png"
            W.shot(str(shot), j["x"], j["y"], j["w"], j["h"], 20)
            rec(f"a side dock {tag} {want} via {how}", ok, f"layout={t.layout()} rect=({j['x']},{j['y']},{j['w']},{j['h']}) want=({ex},{ey},{ew},{eh}) work={m['work']} dpi={m['dpi']} shot={shot.name}")
# b. banner top on each monitor, several times
for m in mons:
    tag = m["name"].split("\\")[-1]
    wx, wy, ww, wh = m["work"]
    for n in range(4):
        how = "drag" if n % 2 == 0 else "shell"
        move_to(m)
        if how == "shell":
            t.set_layout("banner_top", 1.0)
        else:
            sx, sy = L.header_point(t)
            W.drag(sx, sy, wx + ww // 2, wy + 2, steps=40); time.sleep(1.0)
        time.sleep(0.5)
        j = t.info(); sv = status_visible()
        vis = bool(sv) and sv["top"] >= 0 and sv["bottom"] <= sv["ih"]
        ok = t.layout() == "banner_top" and j["y"] == wy and vis
        shot = OUT / f"dock-{tag}-banner-{n}-{how}.png"
        W.shot(str(shot), j["x"], j["y"], j["w"], j["h"], 10)
        rec(f"b banner_top {tag} #{n} via {how}", ok, f"rect=({j['x']},{j['y']},{j['w']},{j['h']}) work.y={wy} drift={j['y']-wy} status={sv} dpi={m['dpi']} shot={shot.name}")
# b2. moving from the main screen to the portrait screen
main = next(m for m in mons if m["primary"]); port = next((m for m in mons if not m["primary"]), None)
if port:
    for n in range(2):
        move_to(main, "banner_top") if False else None
        move_to(main)
        t.set_layout("banner_top", 0.9)
        j0 = t.info()
        sx, sy = L.header_point(t)
        wx, wy, ww, wh = port["work"]
        W.drag(sx, sy, wx + ww // 2, wy + 2, steps=60); time.sleep(1.2)
        j = t.info(); sv = status_visible()
        ok = t.layout() == "banner_top" and j["y"] == wy and bool(sv) and sv["top"] >= 0 and j["x"] >= wx and j["x"] + j["w"] <= wx + ww
        shot = OUT / f"dock-main-to-portrait-{n}.png"; W.shot(str(shot), j["x"], j["y"], j["w"], j["h"], 10)
        rec(f"b banner main->portrait #{n}", ok, f"from=({j0['x']},{j0['y']},{j0['w']},{j0['h']}) to=({j['x']},{j['y']},{j['w']},{j['h']}) work={port['work']} status={sv} shot={shot.name}")
t.stop()
json.dump(res, open(OUT / "dockcheck.json", "w"), indent=1)
print(sum(1 for r in res if r[1]), "of", len(res), "pass")
