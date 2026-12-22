# Desktop tile: research and design (v1.3, phase 1)

(v1.3 in the post-v1 roadmap, where the tile replaced the older "habits" v1.3.)

Status: design approved (H, Redline 2.1). No app code yet.

## What the tile is

A small always-available window that shows what Jarvis is doing, without
needing the console: Jarvis state, Spotify now playing (with art), Steam
status, recent commands and the replies quiet mode didn't speak, a small
audio visualizer, and a pop-out console. It can be collapsed to a pill,
moved anywhere (any monitor) and remembers where it was.

The tile is a **view and a remote**, never a second brain. Jarvis
(Python) keeps doing all listening, routing and tool calls. If the tile
crashes or is closed, Jarvis carries on; if Jarvis is off, the tile says so
and waits.

## Shape of the build

```
Jarvis (Python, `jarvis run`)          Tile (Tauri 2: Rust host + one WebView2)
  VoiceLoop / CommandHandler   <--->   Rust: socket client, art cache, window,
  jarvis/tilebus.py (new)       NDJSON        full-screen watch, pause logic
   - pushes events                     UI: plain TypeScript + CSS, no framework
   - accepts a few requests                (Svelte only if it earns its place)
```

### Link between Jarvis and the tile

- **Transport:** TCP on `127.0.0.1`, random free port, newline-delimited
  JSON. The tile must send a per-run token first. Following the "secrets
  only in Credential Manager" rule, the token is never written to a file:
  Jarvis starts the tile and hands it the port and token on the tile's
  stdin. If the tile is started on its own, it reads them from Credential
  Manager (service `jarvis`, entry `tile_link`, rewritten by Jarvis at each
  start). Stdlib only on
  the Python side (`asyncio` streams), `std::net` / tokio on the Rust side.
  A Windows named pipe would avoid the port, but Python's stdlib has no
  public pipe server; localhost + token is the simpler safe option.
- **Jarvis -> tile (events):** `state` (listening, working, speaking,
  muted, asleep, error), `command` (heard text, tool, result, timing),
  `reply` (text, spoken or quiet), `now_playing` (title, artist, album,
  art URL, progress, duration, is_playing), `steam` (running game,
  started at), `level` (visualizer bands, only while the tile asks for them).
- **Tile -> Jarvis (requests):** `mute_listening`, `talk_now`,
  `media` (play/pause/next/prev), `typed_command` (console input, goes
  through the same `CommandHandler`, so the same narrow tools and the same
  confirmations), `confirm_answer` (yes/no), `history` (older log entries
  before a given time, in pages; Jarvis reads them from
  `logs/commands.jsonl`, the tile never reads files), `want_levels` on/off,
  `want_now_playing` on/off, `ping` (for the link readout),
  `get_settings` / `set_setting` (see "Settings in the app").
- **No new powers:** the tile can't do anything a spoken command can't,
  with one deliberate exception: the settings menu can change Jarvis's
  config, including the apps whitelist. `set_setting` only accepts keys on
  an explicit list in `tilebus.py`, each checked by the typed config, and
  never touches keys or tokens.
- **Reconnects:** the tile retries every 2 s (backing off to 10 s) and shows
  "Jarvis is off" meanwhile. Jarvis keeps a ring buffer of the last 200
  events so a fresh tile can fill its log at once; anything older comes
  through `history`.
- **Lifecycle:** `jarvis run` starts the tile exe when `[tile] enabled =
  true`; the tray gets "Show tile". The tile never starts Jarvis.

### Where the data comes from (and what it costs)

- **Spotify:** Jarvis polls currently-playing only while the tile is
  visible and wants it: every 5 s while playing, 15 s while paused, never
  while the tile is paused. Progress ticks locally between polls. Album art
  URL (`i.scdn.co`) is fetched once per album by the Rust side, cached on
  disk (small 300 px size), and handed to the UI as a local image, so the
  WebView never loads anything remote (strict CSP).
- **Steam:** running game from `HKCU\Software\Valve\Steam\RunningAppID`
  (a registry read every few seconds, nearly free), name from the library
  scan Jarvis already has. Downloads and playtime are voice answers since v1.4; with no game running the
  Steam row shows a download and its progress (PR 52).
- **Recent commands / quiet replies:** already produced by
  `CommandHandler` and `commands.jsonl`; sent as events, nothing re-read.
- **Visualizer:** Jarvis already computes 80 ms mic frames. While the tile
  is visible it sends 12 bands per 80 ms frame (12.5 Hz) from the mic while
  listening and from Piper's output while speaking (cheap: one small FFT
  per frame); the UI eases between frames so it looks smooth.
  Idle shows a still line, with no animation loop running. Music-reactive
  mode (WASAPI loopback of everything playing) is possible later as an
  opt-in, since it means analysing audio all evening.

## Keeping it light

Budgets to check with `jarvis bench`-style measurements on the PC:

| What | Target |
| --- | --- |
| CPU, visible, idle | < 0.5 % of one core |
| CPU, visible, visualizer running | < 2 % |
| CPU, paused (hidden or game in front) | ~0 % (no timers, no polling) |
| RAM, whole tree | Rust host ~10-15 MB; WebView2 is most of the rest. Aim for < 120 MB visible, lower when paused |
| Start to first paint | < 600 ms |

WebView2 (the Edge engine Tauri uses on Windows) is where the memory goes:
every WebView2 has its own browser, renderer and GPU processes. So:

1. **One window, one WebView.** The pop-out console and the notice window
   (see "Where notices go") are created on demand and destroyed when done
   (not hidden), so they cost nothing when unused. Both share the tile's
   WebView2 environment, so they add a renderer, not a whole browser.
2. **No framework runtime, no remote assets.** Plain TypeScript and CSS,
   fonts bundled, under ~100 KB of UI. Strict CSP.
3. **Draw only on change.** UI updates come from events. The visualizer is
   the only `requestAnimationFrame` loop and runs only while levels arrive.
   No CSS animation runs at idle (a "breathing" idle glow is a CSS animation
   that the GPU process still ticks; it's limited to listening and working
   states and stops when paused).
4. **Cheap effects.** No CSS `backdrop-filter` blur over the desktop; for
   the glass look use the native Windows Mica/Acrylic backdrop
   (`window-vibrancy` crate), which the compositor draws. Shadows and
   blurs are static.
5. **Pause properly.** When paused, the Rust side tells the UI to stop
   its loop, tells Jarvis to stop sending levels and now-playing polls, and
   sets WebView2's `MemoryUsageTargetLevel` to Low (`ICoreWebView2_19`,
   reached through Tauri's `with_webview` -> controller). Microsoft says
   LOW may swap WebView memory to disk and that the app must set it back to
   NORMAL on return. (`TrySuspend` is stronger but freezes the page's
   scripts, so on resume the UI would have to catch up on everything it
   missed; LOW keeps it current at almost no cost.) Tauri's own
   `background_throttling` option doesn't apply on Windows.
6. **Release build hygiene:** `opt-level = "s"`, LTO, `panic = "abort"`,
   strip symbols; WebView2 runtime is the one already on Windows
   (no bundled runtime).

### Pause setting

`[tile] pause_when = "never"` (options: `never`, `hidden`,
`hidden_or_fullscreen`). "Hidden" = minimised, collapsed to the tray, or
completely covered. "Full-screen" is checked every 2 s by the Rust side:

- `SHQueryUserNotificationState` returns `QUNS_RUNNING_D3D_FULL_SCREEN`
  for exclusive full-screen games and `QUNS_BUSY` for full-screen apps.
- Most games now run **borderless windowed**, which that API can miss, so
  also check whether the foreground window covers its whole monitor (and
  isn't the desktop or shell).
- Extra option `fullscreen_scope = "same_monitor"` (default) or
  `"any_monitor"`: with the tile on a second monitor, Aaron may want it to
  keep running while he games on the main one.

## Window behaviour

- Frameless, rounded, no taskbar button (`skip_taskbar`), optional
  always-on-top (pin button). Drag anywhere on the header to move;
  snaps to screen edges and corners within 16 px.
- **Collapse to pill:** one click (or a hotkey) shrinks it to a small pill
  showing state and song; the pill is the same window resized, so no second
  WebView.
- **Remember position:** `tauri-plugin-window-state` saves position, size,
  collapsed or not, pinned or not. On start, if the saved spot isn't on any
  current monitor (monitor unplugged, resolution changed), move it to the
  same corner of the primary monitor. Positions are stored in physical
  pixels per monitor, so mixed DPI (e.g. 100 % + 125 %) stays right.
- **Pop-out console:** separate window with the full log (commands, tool
  calls, timings), a text box for typed commands, and filters. Closed =
  destroyed.

## Accessibility and polish

- All controls are real buttons with keyboard focus; the tile works without
  a mouse (Tab, Enter, Esc collapses).
- Respects Windows "show animations" (prefers-reduced-motion): the
  visualizer becomes a level bar, no glows.
- State is never colour alone: each state has a word and an icon shape.

## How the look was chosen (mockups)

The mockups are in a private design canvas (linked in the project thread).
Round 1 tried three directions: a quiet Windows 11 "glass" tile (rejected),
an instrument-panel HUD and a retro green-screen terminal (both liked).
Rounds 2 and 3 mixed the HUD with the terminal glow and tried cyberpunk
looks. "H, Redline 2.1", built on Aaron's reference below, won.

## Look: where it's heading (Aaron, 2026-12-17)

Reference Aaron chose: Vladimir Vilimovsky's "Cyberpunk 2077 User Interface
(Part 2)" on Behance (https://www.behance.net/gallery/133185623). What H takes
from it (style ideas only, no logos, screens or assets copied):

- Palette: red #F75049 as the main colour, cyan #5EF6FF for what's active or
  selected, darkest blue #0E0E17 as the ground, white rarely. Secondary
  colours used sparingly (green #1DED83 for Spotify, gold for working).
- Type: Rajdhani for everything, Orbitron only for small secondary titles.
  Both are SIL Open Font License fonts, so they can be bundled with the tile.
- Building blocks: cells with a dark red-tinted fill, a thin red outline and
  one clipped corner; a thin bracket bar on the left of a highlighted cell.
- Button states: idle = faint outline on dark; hover = full outline;
  active = red fill around 40 %; click = solid bright flash.
- Layout habits: value over a tiny caption ("12 MS / VOICE LINK"), tabs
  with an underline, cyan key prompts along the bottom, small tick marks
  at the edges, a faint grid and a red glow in the background.

## Decisions (Aaron, 2026-12-17)

Chosen look: **H, Redline 2.1** (mockup canvas, page "H refined"). Keep all of:

- Every state, each with a word and a colour: listening (cyan), working,
  speaking, **confirm** (gold, with YES and NO buttons as well as the spoken
  answer), muted, asleep, **offline** (Jarvis not running: tile dims, keeps
  the last known song and game) and **mic lost** (bright red banner).
- **CPU / GPU / link readout** in the tile header (also in the banner).
  CPU % from Windows performance counters; GPU °C from the same reader
  the v1.4 "GPU temp" command uses (LibreHardwareMonitor's web server on
  port 8085, HWiNFO shared memory as a fallback; a dash when neither
  answers); link = the
  tile-to-Jarvis `ping` time. Read every 2 s while visible, never while
  paused.
- **Scrollable log:** about 10 rows visible, scroll back through history.
  The tile keeps the latest ~200 events in memory; scrolling past that loads
  older ones from `logs/commands.jsonl` in pages, on request only. Only the
  visible rows are drawn (a windowed list), so a long history costs nothing
  while idle. Quiet replies get a cyan marker.
- **Sizes (v1.3.2): one adaptive tile.** The floating tile is resizable from every edge and corner
  (8 px invisible grips on the page; the grip press hands the resize to Windows, so it is smooth and
  uses the real resize cursors). The *form* follows the size:

  | Height (logical px) | Form |
  | --- | --- |
  | grows past 450, or shrinks to 430 | full tile / compact (log rows by height) |
  | grows past 120, or shrinks to 100 | compact / pill forms |
  | below that | pill (320 wide) or mini pill (narrower than about 220) |

  The 10 px of hysteresis means a boundary never flickers. Inside each form the content is fluid (log
  rows by height, bars by width, text truncates). Sizes within 12 px of a preset (420 x 800, 320 x 170,
  320 x 44, 140 x 32) stick to it while resizing; hold Alt to resize freely. The smallest size is the
  mini pill (140 x 32), the largest 900 x 1600 and never more than the work area minus a 16 px margin.
  The size is remembered per form and per monitor (`sizes` in `tile-settings.json`, logical px, so a
  scaling change keeps it) and restored when you switch forms or restart; the tile is always pulled
  fully back onto the screen when a resize ends. A banner is not resizable (it is docked: drag the tile
  to the top or bottom edge, where a dashed outline previews it; drag it away to go back).
  Picked also in the console's Settings, from the right-click menu (direct picks plus **Larger** and
  **Smaller**), by the smaller / larger buttons (tooltips name the form they go to; double-click the
  header, or press twice, toggles the full tile and back) and by voice: "banner mode", "tile to compact",
  "make the tile bigger / smaller" (one form at a time), "show / hide the tile" (also "widget"). These
  are fast-path rules in `jarvis/router.py` calling the `tile` tool; looser wording goes to Claude, which
  has the same tool while `[tile] enabled` is on.
- **Notices:** small pop-ups for what quiet mode didn't say out loud, and
  for errors (in red). They appear when the tile is compact, a banner, a
  side strip, a pill or a mini pill, never on the full tile (its log already shows them).
  They fade after about 6 s; confirm and error notices stay until answered
  or fixed.
- **Where notices go** (Aaron, 2026-12-17): `[tile] alerts_on = "screen2"`
  (default) or `"tile"`. With `screen2`, notices pop up in the top-right
  corner of the second monitor wherever the tile is, so they're visible
  while a game runs full screen on the main one. Details:
  - The screen is remembered by its monitor device name, not its number,
    so it survives restarts and re-plugging. If it's missing, notices
    follow the tile.
  - Notices use a small second window that exists only while one is
    showing. It shares the tile's WebView2 environment (same browser
    process), so it adds one light renderer briefly and nothing when idle.
  - That window must never take focus: Tauri's `focusable(false)` (to
    verify that it sets `WS_EX_NOACTIVATE` on Windows; otherwise set it
    ourselves before the first show), `WS_EX_TOOLWINDOW` for no taskbar
    button, and shown with `SW_SHOWNOACTIVATE`. Expected: clicking Yes/No
    on a confirm notice works without pulling the game out of full screen.
    Verify on the PC with both a borderless and an exclusive full-screen
    game.
  - Rule: a notice is skipped only when the full tile is visible on the
    screen the notice would go to. A full tile on screen 1 doesn't stop
    notices on screen 2 (the game may be covering it).
  - With `fullscreen_scope = "same_monitor"` (default), a game on screen 1
    doesn't pause the tile or the notices on screen 2. Notices are never
    paused: they are rare, and showing them while you're in a game is the
    point. When the tile itself is paused, it still asks Jarvis for
    notices.

## Settings in the app (Aaron, 2026-12-17)

Aaron wants a full settings and config menu in the tile, so that as much as
is sensible is managed in the app, not by editing `config.toml` or code. He
also wants drag-to-dock kept. This is a core part of v1.3 and needs heavy
testing.

- **Scope:** tile settings (layout, screen, alerts on, pause rules, on top,
  remember position) plus Jarvis settings: wake sensitivity and phrases,
  reply mode and voice engine/voice, hotkeys, Discord mute, Voicemeeter
  channel names, the apps whitelist and nicknames, game aliases, Spotify
  playlist shortcuts, Steam, start at logon. Each field shows what it does in
  plain words, validates as you type, and applies live where it can (or says
  "applies after restart").
- **How it is saved:** Jarvis owns the config. The tile sends
  `get_settings` / `set_setting` over the link; Jarvis checks the value
  against the same typed config (`jarvis/config.py`, unknown keys still
  refused) and writes it with `tomlkit`, which keeps the file's comments.
  Hand edits keep working: Jarvis notices the file changed and sends the
  tile fresh settings (the tile never reads files).
- **No personal hardware in the design** (Aaron, 2026-12-17): the tile
  and its messages say "microphone", "speakers", "headphones", never a brand
  or model, since Jarvis may be packaged for friends with other gear. The
  actual device appears only where you pick it (Settings > Audio: a list of
  the mics Windows reports, with a level meter to check it).
- **Not in the app:** keys and tokens stay in Credential Manager. The app
  can show "set / not set" and open `jarvis keys`, but never shows a key.
  Anything that would widen what Jarvis can do (new apps in the whitelist)
  is allowed, since Aaron chooses it, but the whitelist stays a list of
  named programs, not a shell.
- **Testing:** every setting gets a unit test for load/validate/save and a
  round trip through the tile link; a UI test drives each settings page in
  every layout and state. Those run in CI. Drag-to-dock on one and two
  monitors, mixed DPI and notices over a full-screen game can't run on a
  CI runner, so they go on the on-PC verify list.

## Changes since v1.3 (kept in step with the mockup canvas)

The mockup canvas has a page "v1.4 and next" with nine boards: the music card that follows Spotify
or the browser, side docking, v1.4 on the tile, follow-up listening, v1.6 briefings on the tile, the
console settings revamp, Discord call alerts, the briefing button, and the stop button. Each item there is tagged built, in review or
planned. Every change that touches the tile updates the canvas and this section.

- **Side docking (built, PR 48; made slim in PR 62).** Layouts `side_left` and `side_right`. After
  Aaron's first real test the 340 px full-height block became a slim strip: 132 px wide, at most
  760 px tall and never more than 60% of the work-area height, centred up and down, flush with the
  edge, on a solid background. Top to bottom: the state word (19 px; FOLLOW-UP with its drain bar
  during a follow-up), a small visualizer that fills spare height, the source label ("YOUTUBE ▾", no
  app name) that opens the same source menu as the full tile, 64 px art, a two-line title, the
  channel or artist, progress, 30 px previous / play-pause / next, the game row ("STEAM 1 H 12 M"
  and the name, or "DOWNLOAD 43%"), then CPU % and GPU °C. Under 520 px tall the visualizer hides,
  under 420 px the game row too. Dock by dragging to a side edge (within 24 px; within 6 px when the
  edge borders another screen, so crossing to the next screen doesn't dock by accident; in a corner
  top and bottom win), from the right-click menu (Dock left / Dock right), the Layout setting, or by
  voice ("dock the tile on the left / right"). Smaller / Larger from a side dock go to pill /
  compact; undocking floats it in its previous form. Notices pop up as usual and move left of a
  right-hand strip only when they would overlap it.
- **Window look (PR 62).** Tile windows are 98% opaque; the banner and the side strip are solid.
  The banner's status and visualizer cells shrink first so the song title keeps its room (PR 61).
- **Music card follows what played last (built, PR 50).** The song card shows the source that most
  recently started playing: Spotify, or a browser video (YouTube in Chrome, Edge or Firefox) read
  through Windows' media controls (GSMTC). Show and control only, no YouTube search.
  - The source label ("SPOTIFY // NOW PLAYING", "YOUTUBE // CHROME") and the card's left edge take
    the source colour (Spotify green, browser off-white).
  - The label is a button: a menu lists Auto (follows the most recent) and each live source with what
    it is playing. A pick holds until any source starts playing again; Auto goes back to following.
    A paused source stays shown until another one starts. Sources that close drop out.
  - The full tile keeps its PREV / PAUSE / NEXT row (34 px buttons); hovering swaps the progress bar
    for a volume slider. Volume is Spotify's own for Spotify, and the browser's session volume in the
    Windows mixer for a browser (Windows media controls have no volume), so for a browser the slider
    only appears while it is making sound. The page's own player is never touched.
  - For a browser the art is the tab's thumbnail (YouTube's video image, PR 60). When the browser's
    media controls keep the title of another queue item, the card uses the playing window's title
    instead and drops the channel and art (seen in Opera, PR 62).
  - Clicks and voice (pause, skip, previous, volume) act on the shown source. Spotify-only commands
    (playlists, "like this song", the sleep timer) always go to Spotify. "Switch to YouTube" / "show
    Spotify" pick a source; "what's playing" names it.
  - Compact shows a small source word above the title, the pill a short tag (SPT / YT), the mini pill
    no music; banner and side strip use the same label and menu as the full tile.
- **v1.4 commands on the tile (built).** PC controls (lock, sleep, switch window, shutdown, restart,
  quit game), temperatures, Steam downloads and playtime, like song, add to playlist, sleep timer and
  routines all show as log rows and, where the form has no log, as pop-up notices. Shutdown, restart
  and quit game use the confirm state (spoken yes or the YES / NO buttons). The wake speech check
  (PR 41) has no visual: a wake from chatter that isn't speech is dropped and the tile stays on
  Listening.
- **Tile additions for v1.4 (built, PR 52):** the readout shows CPU % and the real GPU °C; a green
  heart before the song title when it is in Liked Songs (it relies on a Spotify endpoint not yet
  confirmed live; if that fails, no heart shows); a violet "SLEEP 23 MIN" tag in the card header
  while a sleep timer runs; with no game running, the Steam row shows a download ("STEAM //
  DOWNLOADING", name, percent) on the full tile, banner and side strip. Mock-UI flags for checking
  them: `?source=browser`, `liked=1`, `sleep=23`, `download=43`, `nogame=1`.
- **v1.5 on the tile (built, PRs 54-55).** "Remember / forget", quick answers, "play my usual" and
  "launch what I played last" show as ordinary log rows; the answers are spoken or, in quiet mode,
  pop up as notices like any other news. No new visuals.
- **Follow-up listening state (built, PR 57).** After a spoken Claude answer Jarvis listens again
  for a few seconds without the wake word (`[followup]`, 6 s, up to 3 turns), and the tile shows its
  own state for it:
  - Jarvis sends a state event `state = "followup"` with `window_s`, `turn` and `max_turns` when the
    window opens; the tile draws the countdown itself. An older tile treats the unknown state as
    listening.
  - Full tile: the cyan word FOLLOW-UP, a "1 OF 3" turn tag in the status header, the line "Go ahead, no need to say
    Jarvis" and a thin cyan bar that drains over the window. Pill: "Go ahead · 2 of 3" with a draining
    bottom edge. Mini pill: "Ask more". Compact and side strip: the word, the line and a drain bar
    under the visualizer; on the banner the bar runs along its bottom edge. Command events and
    history rows carry `followup: true`, and those log rows are indented with a cyan "↳ FOLLOW-UP"
    mark. Mock UI: `?state=followup`.
  - Talking moves it to Working as usual; silence returns it to Listening with no chime. Never shown
    while muted or asleep, no notices, no pulsing; with reduced motion the bar steps once a second.

- **v1.6 briefings on the tile (built).** The briefing itself is a page of its own (see
  `docs/briefing.md`), not part of the tile. On the tile:
  - The daily offer uses the confirm state: "Your briefing's ready. Want to hear it?" with the
    same YES / NO buttons and sticky confirm notice as closing an app; a spoken or clicked yes
    reads it and opens the page on the second screen. In quiet mode there's no spoken offer, only a
    notice "Briefing ready" ("Say brief me to hear it").
  - A reminder coming due pops up a notice titled "Reminder" (level `quiet`) and is said out loud
    (quiet mode: chime only). "Brief me", "show my briefing", "what are my reminders" and "remind
    me to ..." show as ordinary log rows.
  - Settings > Briefing in the console: daily briefing on/off, offer each day, wait in a game or a
    call, weekly recap day, weather location (auto / city / off) and city, units, news topics and
    feeds, page look and which screen it opens on.

- **Briefing window (built, PR 72).** When Jarvis says the tile can open pages (the tile's hello
  carries `can: ["open_page"]`), the briefing page opens in a window of the tile itself instead of
  a browser, so it works without Edge. It goes on the second screen (a portrait screen first, at
  its full work area including the frame), and a second request reuses the same window. Only
  `http://127.0.0.1:<port>/` pages of Jarvis's own are allowed; popups are refused and links leave
  for the normal browser. Esc or the page's close button closes it.
- **Console settings revamp (built, PR 70).** The console's Settings tab is rebuilt:
  - A search bar on top (Ctrl+F) searches every page; results come best match first under red page
    tags, matched words in cyan. "Changed" and "Show advanced" chips sit beside it.
  - Pages on the left: General, Tile, Wake word, Listening, Speech recognition, Voice, Hotkeys,
    Music, Apps and games, Audio mixer, Discord, Briefing. A gold diamond marks a page with changed
    settings. Under 640 px wide the list becomes a strip across the top.
  - A changed setting has a gold bar on its left and a Reset that offers Undo.
  - Settings that apply only after a restart carry an AFTER RESTART tag; a gold bar on top lists the
    waiting ones with "Restart Jarvis" (Jarvis exits with code 75 and the watchdog starts it again).
    The tray menu has Restart too.
  - The Tile page gains "Screen for alerts", and screen pickers include Automatic.
  - General starts with "What Jarvis calls you" (`user.name`, PR 74, for shared copies), then
    Startup, Web lookups (PR 89: on/off, most searches per day, most per question) and Question
    history (remember my questions, how many days), with "For testing" last.
  - Name -> value lists show what goes in each box of an empty row ("Nickname" -> "Discord name",
    "Nickname" -> "Game", and so on).

- **Discord call alerts and lists (built, PRs 80-83).** On the tile, a friend joining a watched
  Discord voice channel you're not in shows one quiet notice, "Discord call", that names who is
  there, friends first. One friend is enough by default; as more join, the same notice updates (at
  most every 30 s) instead of stacking new ones. Never spoken. In Settings > Discord, "Servers to
  watch" and "My Discord friends" are filled when the page opens (the servers you're in; the people
  Jarvis has seen), with a plain list as fallback. Up to 6 choices show as tick chips; more become a
  drop-down (PR 85): a field naming the first two picks ("Sam, Kai and 3 more"), and a panel with a
  search box and a scrolling list of square ticks (filled red when picked, cyan outline on keyboard
  focus). It stays open while you tick; Esc or a click outside closes it. "Most channels to watch" (advanced,
  0 = no limit) is new, and the watch settings apply at once, without a restart. "Nicknames for
  people" (PR 88) is a name -> value list: what you call someone, and their Discord name (Jarvis
  shows names, not ids, and stores the id); "call that person Metal Wolf" fills it by voice.
- **Briefing button (built).** The full tile's header has a page icon between the pin and the
  console button: [pin] [briefing] [console] [-]. A click opens today's briefing page in its own
  window without reading it out (tile request `open_briefing`). While today's briefing is ready but
  not yet opened or heard, the button turns cyan with a small cyan square in its top-right corner
  (event `briefing` {ready, seen}, replayed to a new tile); with no event the button stays plain.
  If the page can't open, the button flashes red for 4 s and its tooltip gives the reason. Only on
  the full tile: the smaller sizes keep "open my briefing" by voice. On a narrow full tile the
  header tightens, and under 380 px the GPU readout gives way so the buttons stay whole.
- **Stop button while Jarvis speaks (built).** A red-outlined STOP chip with a filled square, shown
  only in the speaking state; a click cuts the reply off (tile request `stop_talking`, answers
  {stopped}) and hides the chip until the next reply. Full tile: right of the big SPEAKING word (on a
  full tile under 420 px wide it moves up beside JARVIS // STATUS, in place of the SYS tag). Compact:
  before the size buttons. Side strip: a full-width chip under the word. Banner and pill: a square
  icon button (top-right of the banner's status cell; before the pill's size buttons). Mini pill: none
  (too small); use voice or the hotkey there.

## Build plan after Aaron picks a look

1. `jarvis/tilebus.py` + tests (protocol, ring buffer, token check), wired
   through `VoiceLoop`'s existing `on_state` / `out` callbacks and the
   command handler. No change to the wake-word or listen code.
2. `tile/` Tauri app: window, socket client, art cache, pause logic.
3. UI in the chosen look (H): states, sizes, notices, scrollable log; pop-out console.
4. Settings menu (see "Settings in the app") with `get_settings` /
   `set_setting` on the link, and drag-to-dock, with the tests listed there.
5. Measurements against the budgets on the PC; separate CI job that builds
   the tile only when `tile/` changes.

## Sources

- Extended window styles (`WS_EX_NOACTIVATE`, `WS_EX_TOOLWINDOW`):
  https://learn.microsoft.com/windows/win32/winmsg/extended-window-styles
- `ShowWindow` and `SW_SHOWNOACTIVATE`:
  https://learn.microsoft.com/windows/win32/api/winuser/nf-winuser-showwindow
- Tauri `WebviewWindowBuilder` (`focusable`, `focused`, `skip_taskbar`):
  https://docs.rs/tauri/latest/tauri/webview/struct.WebviewWindowBuilder.html
- Microsoft, WebView2 performance:
  https://learn.microsoft.com/microsoft-edge/webview2/concepts/performance
- `ICoreWebView2_19` (MemoryUsageTargetLevel):
  https://learn.microsoft.com/microsoft-edge/webview2/reference/win32/icorewebview2_19
- `SHQueryUserNotificationState`:
  https://learn.microsoft.com/windows/win32/api/shellapi/nf-shellapi-shqueryusernotificationstate
- Tauri `WebviewAttributes` (background throttling unsupported on Windows,
  `additional_browser_args`):
  https://docs.rs/tauri-runtime/latest/tauri_runtime/webview/struct.WebviewAttributes.html
- `tauri-plugin-window-state`: https://docs.rs/crate/tauri-plugin-window-state/latest
