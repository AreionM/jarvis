# Tile: contracts between the parts

The tile has three parts built in parallel. This file is the contract between
them; change it first, then the code. Design: `docs/tile-design.md`.

```
Jarvis (Python)  --NDJSON over 127.0.0.1-->  Tauri shell (Rust, tile/src-tauri)  --Tauri events/commands-->  UI (TypeScript, tile/ui)
jarvis/tilebus.py                            link client, windows, pause logic                              Redline 2.1 views
```

## 1. Jarvis <-> shell (the link)

Implemented by `jarvis/tilebus.py`; read its docstring for the exact framing.

- Start: Jarvis spawns the tile exe and writes one line on its stdin:
  `{"port": 51234, "token": "..."}`. The shell keeps the token in memory only.
  Started by hand with no stdin line (development), the shell shows
  "Jarvis is off" and retries reading nothing; `--dev-port P --dev-token T`
  args are accepted only in debug builds.
- Shell sends `{"type":"hello","token":"..."}` first. Then it receives
  `welcome`, the backlog of events, and live events.
- Events (`type: "event"`, with `seq`, `ts`, `kind`):
  - `state`: `state` = listening | followup | working | speaking | confirm | muted | asleep | error | stopped; optional `line` (plain-words subtitle), `prompt` (confirm question). `followup` (v1.5) means a follow-up window is open (no wake word needed) and carries `window_s`, `turn` (1-based) and `max_turns`; speech starting sends `working`, the window ending with nothing heard sends `listening` (no chime). It is never sent while muted or asleep, and makes no notice. A tile that doesn't know `followup` should treat it as `listening`. `command` events from a follow-up carry `followup: true` (history rows too).
  - `command`: `text` (what was heard), `route`, `tool`, `ok`, `result`, `seconds`.
  - `reply`: `text`, `spoken` (bool; false = quiet reply, shown with a cyan marker).
  - `notice`: `level` = done | spotify | quiet | confirm | steam | error, `title`, `text`, `sticky` (bool: stays until answered/fixed), `id`.
  - `now_playing`: `title`, `artist`, `album`, `art_url`, `progress_ms`, `duration_ms`, `is_playing`, plus `volume_pct`, `source` (`spotify`|`browser`), `source_label`, `source_app`, `sources` (live players for the menu: `{id,title,playing,label}`), `pick` (`auto` or the held source), `liked` (bool or null), `sleep_min` (minutes left on the sleep timer or null); or `{"none": true}`. Request `music_source {source: auto|spotify|youtube}` picks the player; `media` and `volume` act on the shown one.
  - `steam`: `game` (name or null), `app_id`, `started_at` (ISO), `download` (`{name, pct}` for a Steam download in progress, pct null until it starts; or null).
  - `readout`: `cpu_pct`, `gpu_c` (null if unknown) — sent by Jarvis every 2 s while the tile wants it.
  - `level`: `bands` (12 floats 0..1), 12.5 per second, only while wanted. Not kept in the backlog.
  - `settings`: `values` (full settings object, see section 3) after any change, and `pending_restart` (keys saved this run that wait for a restart).
- Requests (`{"type":"request","id":n,"name":...,"args":{...}}` -> `response`):
  `ping`, `mute_listening` {on}, `talk_now`, `stop_talking` (cuts Jarvis off while it speaks; answers {stopped: bool}), `media` {action: play|pause|next|previous},
  `typed_command` {text}, `confirm_answer` {yes: bool}, `history` {before?, limit?},
  `want_levels` {on}, `want_now_playing` {on}, `want_readout` {on},
  `get_settings`, `set_setting` {key, value}, `restart_jarvis` (see section 3).

## 2. Shell <-> UI (inside the app)

- Shell -> UI: Tauri event `bus` with the raw link message (event, welcome,
  response) as payload; Tauri event `link` with `{"up": bool}`; Tauri event
  `layout` with `{"layout": "full"|"compact"|"banner_top"|"banner_bottom"|"side_left"|"side_right"|"pill"|"mini_pill", "screen": "...", "paused": bool}`.
- UI -> shell (Tauri commands):
  - `bus_request(name: string, args: object) -> result` (rejects with the error text).
  - `set_layout(layout: string)`; `dock_preview(edge: "top"|"bottom"|"left"|"right"|null)` while dragging.
  - `start_drag()`; `open_console()`; `hide_tile()`; `quit_tile()`.
  - `tile_settings() -> object`, `set_tile_setting(key, value)`: settings the shell owns (layout, screen, alerts_on, pause_when, fullscreen_scope, always_on_top, remember_position).
  - `show_notice(notice)`: only used by the shell itself for the notice window; the UI page `notice.html` renders notices it receives as `notice` Tauri events.
- Pages: `index.html` (the tile, all layouts), `console.html` (pop-out console), `notice.html` (notice window, no focus).
- The UI must run in a plain browser with a mock (`ui/src/mock.ts`) when `window.__TAURI__` is missing, so every state can be developed and tested without Rust.

## 3. Settings

`get_settings` returns `{"values": {...}, "schema": [...], "groups": [...], "pending_restart": [...], "can_restart": bool}` where each schema
item is `{key, group, section, label, help, type: bool|int|float|choice|text|list|map|hotkey|device, choices?, item_choices?, min?, max?, restart: bool, optional?, advanced?, keywords?, default?}`.
`set_setting` validates with the typed config and answers `{"ok": true, "restart": bool}` or a plain-words error.
Keys and tokens are never part of either.

Settings page (2026-12-22, `ui/src/settingsview.ts`):
- `group` is the page (the list on the left), `groups` their order; the UI puts its own "Tile" page (shell settings) after General. `section` is a heading inside a page.
- `choices` may be plain strings or `{value, label}`. For `audio.input_device` Jarvis fills `choices` with the microphones Windows reports (`""` = the computer's default).
- `keywords` are extra words search matches ("mic", "timeout"); search also matches label, section, page, choice names, help and the key, every typed word must match, and the best matches come first.
- `default` is what Reset puts back (absent for your own lists such as apps, and for mixer channels). A value that differs from it marks the setting as changed (the "Changed" filter, the gold mark, the dot on the page).
- `advanced` settings are hidden until "Show advanced" (remembered per PC) unless changed; search always finds them.
- `restart_jarvis` works only under the watchdog (`jarvis run`): Jarvis quits with exit code 75 and the watchdog starts it again at once. `can_restart` says whether it is available; otherwise the page says to quit from the tray and start again.
- `item_choices` (type `list`) turns the list into a tick list of those entries (toggle chips for up to 6 entries, a multi-select drop-down with a search box for more). Most are fixed in the schema (mixer channels), but Jarvis may fill some when it answers `get_settings`, from what it knows at that moment: `discord.watch_servers` gets the servers you're in, and `discord.friends` the people Jarvis has seen in watched calls or message notifications (most often seen first). Saved entries that aren't in the fresh list stay in it so they can be unticked. With nothing to offer (Discord link off, nobody seen yet) `item_choices` is absent and the UI shows a plain list. `schema.json` never has these filled-in values.
- `src/schema.json` is the schema as `jarvis settings schema` prints it, used by the mock and the UI tests; a Python test fails when it is out of date.

## 4. Product decisions (Aaron, 2026-12-18)

- Jarvis opens the tile at startup; closing the tile only hides it. The tray icon stays as a backup.
- Ctrl+Alt+T shows/hides the tile (a Jarvis hotkey; Jarvis publishes a `tile` event `{"action": "toggle"}` and the shell shows/hides).
- Click a misheard log row to teach Jarvis the right word: the row offers "Fix what I heard"; the UI sends `teach_alias {heard, meant}` and Jarvis adds it to `[games.aliases]` or the app nicknames through the settings code.
- A volume slider on the song card: what it controls is still being decided (Spotify only is the recommendation). Build the slider UI behind a `volume` request `{target: "spotify"|"pc_audio", percent}` so either choice works.
- Not decided yet (don't build): click a row to re-run it; auto-switch to pill when a game starts.

## 5. As built (2026-12-18)

Additions agreed after the first build, binding from now on:

- Jarvis keeps the tile's stdin open; the tile exits when it closes (no stray tile after a watchdog restart). A new line on stdin moves the link to a new port and token.
- Volume slider: Spotify only (Aaron). `volume {target: "spotify", percent}` -> `{percent}`; `now_playing` carries `volume_pct`.
- Extra requests: `teach_alias {heard, meant}`, `volume`. `state` may carry `word` (e.g. "Mic lost").
- Command notices (v1.3.1): after a command, Jarvis sends a `notice` (`id` `cmd-<n>`, not sticky) when it failed (`error`) or when it has news that wasn't said out loud, e.g. in quiet mode (`spotify` for music tools, `steam` for game launches, else `quiet`). Spoken news and routine actions send none.
- Confirmations: Jarvis sends a sticky `notice` with `id: "confirm"`, and the same id with `sticky: false` and an empty title when it's answered (the UI drops it). A tile Yes/No is used when the spoken answer window ends.
- `tile` event actions: `toggle`, `show`, `hide`, `{action: "layout", layout}`, `{action: "step", dir: -1|1}` (one form smaller/larger along mini pill, pill, compact, full; done by the tile page, the shell ignores it). Voice commands ("make the tile smaller", "tile to compact", "hide the widget") send these through the `tile` tool. `tile` events are never kept in Jarvis's backlog, so a reconnecting tile does not act on them again.
- Shell -> UI events: `dock_preview {edge, screen}`, `tile_settings` after a change.
- UI -> shell commands: `shell_state` -> `{layout, screen, paused, link_up}`, `bus_backlog`, `screens` -> `[{name, label, primary, has_tile}]`, `notice_ready`, `notice_idle`, `notice_size {width, height}`, `open_console(tab?)` (settings live in the console's Settings tab). `show_notice` is gone.
- Free resize (v1.3.2): the page's grips call the shell command `start_resize {edge}` (West, East, North, NorthWest, NorthEast, South, SouthWest, SouthEast); the shell changes `layout` itself as the size crosses a form boundary and emits the usual `layout` event. `tile-settings.json` gains `sizes` (`"form@monitor"` -> `{w, h}` logical px); `tile_settings` does not return it.
- Tile settings add `notice_screen` (monitor device name; null = first non-primary screen).
- Album art: Jarvis downloads it (Spotify's image host only, 200 KB max) and sends it as a `data:` URL in `art_url`, so the tile loads nothing from the internet.
- Levels (v1.3.1, `jarvis/levels.py`): while the tile wants them, Jarvis sends `level` bands from the microphone while you give a command (one per 80 ms mic frame) and from its own voice while it answers (`LevelFeed` follows the playback clock, so bars move with the words; it sends all zeros when the reply ends). 12 log-spaced bands, 80 Hz to 8 kHz, -60 to -12 dB mapped to 0..1.
- GPU temperature in `readout.gpu_c` comes from LibreHardwareMonitor or HWiNFO (see `jarvis/tools/pc.py`); null when neither runs.
- Discord call alert (v1.7, 2026-12-22): when `call_alert_friends` (default 1) or more friends are in a watched voice channel you're not in, Jarvis sends a non-sticky `notice` with `id: "discord-call-<channel id>"`, level `quiet`, title "Discord call", text naming who is there (friends first). As more friends join, the same id is sent again with new text (at most every 30 s), so the UI updates the notice in place instead of adding one. Never spoken.
- Briefings (v1.6): the daily offer sends `state` `confirm` with `prompt` "Your briefing's ready. Want to hear it?" and the usual sticky `notice` `id: "confirm"`; a `confirm_answer` from the tile answers it like any confirmation. In quiet mode, and after a "no", a non-sticky `notice` `id: "briefing"` (level `quiet`, title "Briefing ready" or "Briefing"). A reminder coming due sends a `notice` `cmd-<n>`, level `quiet`, title "Reminder". The briefing page itself is not drawn by the tile (`docs/briefing.md`).

### Briefing window (v1.6 follow-up, 2026-12-22)

- A tile that can show pages announces it in its hello: `{"type":"hello","token":"...","can":["open_page"]}`. Older tiles send no `can` and are never asked.
- Jarvis then sends the `tile` event `{"action":"open_page","url":"http://127.0.0.1:<port>/<token>/","screen":"second"|"main","title":"Jarvis briefing"}` instead of starting a browser (Edge isn't on every PC, and Opera ignores `--app`).
- The shell opens (or, if already open, navigates, shows and focuses) one WebView2 window labelled `briefing`: normal frame, no address bar, title from `title`, only that `url`: parse it and require scheme `http`, host exactly `127.0.0.1`, an explicit port and no user info (`http://127.0.0.1:1@evil.example/` must be refused); apply the same check to every navigation and redirect in that window and open nothing else (new-window requests denied), no Tauri IPC or capabilities for that window.
- Placement, in the shell's own (physical) monitor list: `second` = a non-primary monitor, preferring a portrait one, else the largest; none = the primary. Full work-area height; on a landscape monitor the width is `min(w, max(720, h * 0.5625))`, at the monitor's left edge.
- The page calls `window.close()` on Esc; the shell should close the briefing window then.
- There is no answer to `open_page`: Jarvis assumes the window opened. A shell that can't open it should log why.

### Briefing button (2026-12-22)

- Request `open_briefing` (no args) -> `{ok, message}`: Jarvis opens today's briefing page (built first if there's none yet; through `open_page` when the tile can, else a browser). Not read out. `ok: false` means briefings are off; show `message` as a quiet notice. A failure after `ok: true` arrives as a `notice` with id `briefing`.
- Event `briefing`: `ready` (today's issue exists), `seen` (opened or read today). Sent when an issue is built, when it is opened or read, and at start; the latest one is replayed to a tile that joins. A dot on the button for `ready && !seen`.
