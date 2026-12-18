# Tile QA checklist

Common failure modes for always-on-top, frameless WebView2 widgets on Windows.
Each item is marked **AUTO** (the harness `layouts.py` checks it), **UNIT**
(covered by a unit test) or **MANUAL** (needs a person, a second monitor or
another Windows version). The latest results are in `logs/tile-e2e/summary.md`
(not committed).

## A. Layout switching

1. Every pair of layouts (full, compact, banner top/bottom, pill, mini pill), both directions, via the menu,
   Ctrl+Alt+L, `set_layout` and Settings: exact size for that layout at the current DPI; no frame at the old
   size and no white or black flash; content fits (no scrollbars, no clipped text); nothing stale from the old
   layout (menus, tooltips, hover, dropdowns, focus rings).
2. Anchoring: same monitor, anchored sensibly; never partly off-screen; never under the taskbar (work area, not
   full bounds; taskbar on any edge or auto-hide).
3. Per-layout position memory: move in A, switch to B and back, A returns where it was; survives a tile restart
   and a Jarvis restart; a remembered spot on a monitor that is gone falls back to the main screen.
4. Rapid switching (10 switches in 2 s; a switch during a drag or a menu): consistent end state, no leftover
   windows, no crash.

## B. Right-click menu

5. Opens at the cursor in every layout, fully visible even in mini pill and at screen edges and corners, never
   clipped by the tile window.
6. Closes on: choosing an item, Escape, a click anywhere else (in the tile or another app), the tile losing
   focus, a layout change from any source, the tile hiding, Alt+Tab. Submenu opens on hover and by keyboard,
   and closes with its parent.
7. Checked marks correct (current layout, Always on top); a second right-click while open replaces the menu,
   never stacks two.
8. Opening the menu does not take focus from a full-screen game for longer than the menu is open; focus goes
   back to the previous app afterwards.

## C. Drag and dock

9. Drag by the header only (buttons, slider and log rows still click; no text selection while dragging). Preview
   near the top and bottom edge of each monitor; release docks as a banner; dragging a banner away restores the
   last floating layout under the cursor. Escape cancels. Dragging across monitors with different scaling keeps
   the size right (no jump or double size).
10. Aero Snap and Snap Layouts never grab the tile (no flyout, no half-screen snap, no Win+Arrow maximize); it
    cannot be maximized or minimized into a strange state; double-clicking the header does nothing harmful.

## D. Window behaviour

11. Always on top really stays above normal windows and toggles live. No taskbar button, not in Alt+Tab, never
    takes focus when shown or at startup.
12. Multi-monitor and DPI: 100, 125, 150 %; moving between monitors; changing scaling or resolution while
    running; unplugging the monitor the tile is on; display and PC sleep/resume; explorer.exe restart.
13. Hide and show (X, Ctrl+Alt+T, tray): same place and layout, no white flash; no state that is "shown" but
    invisible.
14. Rounded corners, shadow, transparent edges look right on Windows 11 and 10 (no black corners, no 1 px white
    border), checked with a real screen capture (PrintWindow ignores DWM).
15. Text crispness at each DPI, fonts loaded, no layout shift on first paint.

## E. Robustness and resources

16. The Jarvis link drops and returns mid-switch; a corrupted or out-of-range settings file; never two tiles at
    once.
17. CPU and memory: idle near 0 % after switches; no growth in JS heap or process memory after 100 layout
    switches and 100 menu opens.
18. Keyboard and accessibility: the menu is fully usable by keyboard; focus is visible; Escape always gets out.
19. No JS console errors or Rust panics during the whole run.

## F. Free resize (added with v1.3.2)

20. Every edge and corner resizes with real mouse input, growing and shrinking, and the edges that were not
    grabbed stay put (16 drags). **AUTO** (R1)
21. The form follows the size with hysteresis: compact/full at about 450 going up and 430 going down, pill at about
    100, mini pill below about 220 wide; exactly one change per boundary on a slow 3 px walk both ways. **AUTO** (R2)
22. Sizes within 12 px of a preset stick to it, also while the button is held; Alt resizes freely; nothing snaps
    elsewhere. **AUTO** (R3)
23. Limits: shrinking stops at the mini pill (140 x 32, despite Windows' own 39 px floor); growing stops at the
    work area / 900 x 1600; after a resize the tile is fully on screen. **AUTO** (R4)
24. Each form's size is remembered when switching forms and after a restart. **AUTO** (R5); per monitor and across
    scaling changes: **MANUAL** (needs a second monitor / another DPI)
25. Smaller / larger buttons step one form and their tooltips name the target; a double press on the header
    toggles full and back (and a click or double-click never starts a window drag). **AUTO** (R6)
26. No white flash or stale frame during live resize; animation feel; reduced-motion: **MANUAL** (watch it; the
    page background is transparent and relayout is CSS-only, so there is no JS size loop)
27. CPU while resizing stays low (about 35-55 % of one core while dragging continuously for 4.5 s; idle 0-0.4 %
    after 100 switches). **AUTO** (E17)
28. Resizing across monitors of different scaling, and the grips at 125 / 150 %: **MANUAL**
