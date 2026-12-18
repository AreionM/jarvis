# Tile shell (Tauri)

The Rust side of the desktop tile: the link to Jarvis, the windows, and the
pause logic. The contract is `tile/PROTOCOL.md`; the UI is `tile/ui`.

## Build and run

```
cd tile
npm ci                          # Tauri CLI
npm --prefix ui ci              # the UI's own packages
npm run tauri build -- --no-bundle   # builds ui/dist, then target/release/jarvis-tile.exe
cargo test --manifest-path src-tauri/Cargo.toml
```

Jarvis starts the exe and writes `{"port": P, "token": "T"}` on its stdin,
and keeps stdin open: when it closes (Jarvis quit or restarted), the tile
exits. Started by hand with no stdin line, the tile shows "Jarvis is off".
Debug builds also take `--dev-port P --dev-token T`. A debug build loads the
Vite dev server (`npm --prefix ui run dev`); add `--features custom-protocol`
to serve `ui/dist` instead.

Settings the shell owns are in `%LOCALAPPDATA%\Jarvis\tile-settings.json`
(layout, screens, pause rules, per-layout positions; nothing secret).

## Code

| File | What |
| --- | --- |
| `launch.rs` | stdin launch line, `--dev-*` args |
| `ndjson.rs` | line framing (partial reads, over-long lines dropped) |
| `pending.rs` | request ids, responses, 5 s timeout |
| `link.rs` | TCP client: hello, reconnect 2 s backing off to 10 s, `want_*` off while paused |
| `geometry.rs` | layout sizes per DPI, banner docking, snapping, positions per monitor name, off-screen recovery |
| `drag.rs` | drag-to-dock state machine |
| `policy.rs` | when to pause, which screen gets notices, when to skip one |
| `settings.rs` | the settings file |
| `winplat.rs` | Windows calls (full-screen check, cursor, no-activate windows, WebView2 memory level) |
| `app.rs` | Tauri wiring: windows, commands, events |

## To check on the Windows PC

Built and unit-tested in the cloud, type-checked for Windows, and smoke-run
on Linux against the real `tilebus.py`; none of this has run on Windows yet.

1. Start: the tile appears at the top-right of the main screen without
   taking focus, shows LISTENING once Jarvis is up, and the log fills.
   Closing it (X) hides it; Ctrl+Alt+T brings it back and hides it again.
2. Quit Jarvis from the tray: the tile closes too. Kill Jarvis in Task
   Manager: the tile closes, and the restarted Jarvis opens a new one.
3. Layouts from the menu: full, compact, pill, mini pill, banner top and
   bottom; sizes right at 100 % and at 125 %; each layout comes back where
   you left it after a restart.
4. Drag-to-dock: drag the tile by its header to the top or bottom of each
   screen; a preview shows within about 24 px of the edge and releasing
   docks it as a banner. Drag a banner away: it goes back to the last
   floating size under the cursor. Try with a left-handed mouse setting.
5. Two screens with different scaling: positions and banner sizes right on
   both; unplug the second screen with the tile on it: it comes back on the
   main screen within 2 s.
6. Notices (tile in compact or pill): they show top-right of the second
   screen; with a borderless and with an exclusive full-screen game running,
   a notice appears without the game losing focus or leaving full screen,
   and YES/NO on a confirm notice works. No taskbar button, not in Alt+Tab.
   The notice window disappears after the last notice fades.
7. Pause: hide the tile, or start a full-screen game on the tile's screen:
   Jarvis stops sending levels, song polls and readouts (watch its log), and
   Task Manager shows the tile's WebView2 memory dropping. With the tile on
   the second screen and `fullscreen_scope = same_monitor`, a game on the
   main screen doesn't pause it.
8. Resources: idle CPU near 0 % (Task Manager, all `msedgewebview2` children
   plus `jarvis-tile`), RAM under ~120 MB visible and lower when paused.

## Automated checks

`tile/e2e/` drives the real exe with real mouse and keyboard input (see `tile/e2e/README.md` and
`tile/e2e/QA.md`): `uv run python tile/e2e/layouts.py` with Jarvis stopped. It covers layout switching, the
right-click menu, drag and dock, free resizing (every edge and corner, thresholds, snap, limits, memory),
settings recovery and resource use. Still manual: a second monitor, other DPI settings, Windows 10,
exclusive full-screen games, sleep/resume, explorer restart.

## Windows details worth knowing

- Tauri puts a child window with its own resize strips over an undecorated resizable window; its north-east and
  south-west corners resize one axis only and it takes presses before the page. The shell removes it
  (`winplat::remove_native_resize_borders`); the page's grips (`ui/src/resize.ts`) call `start_resize`.
- tao's `drag_resize_window` passes a pointer where Windows wants the cursor position, hence `begin_resize`.
- A native menu or Windows' resize/move loop runs on the UI thread and nothing that waits for it can proceed:
  pause checks, layout handlers and events for the page run off the async workers (blocking pool, own emit
  thread), otherwise the Jarvis link stalls. Never reposition the window while Windows' resize loop is
  active (`winplat::in_size_move`): it puts its own rectangle back on release.
- Windows will not size a window below about 39 px tall; `WM_SIZING` snaps to the mini pill when a drag
  reaches that floor.
