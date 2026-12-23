# Jarvis: project handoff for Claude Code

A wake-word voice assistant for Aaron's Windows gaming PC. Say "hey Jarvis" plus a command in normal words, and it controls Steam, Spotify, Voicemeeter and everyday apps. The listening runs locally; Claude handles commands that aren't simple fixed phrases.

**This repo is public.** Never commit secrets, logs, memory files, or anything personal beyond what's already in `config.toml`. Commits use the author email `143963080+AreionM@users.noreply.github.com`.

## Status (as of 2026-12-17)

| Phase | State |
| --- | --- |
| 1. Prerequisites | Done: uv, Claude key, Spotify app and sign-in, Piper voice |
| 2. Listen loop | **Verified on the PC** (wake threshold 0.35; ~2.4 s wait + ~1.7 s transcribe) |
| 3. Tools | **Verified on the PC**: Steam, media keys, Voicemeeter, Spotify, apps (14 in `[apps]`) |
| 4. Brain and router | **Verified on the PC**: eval-router all pass; prompt caching works (~2.5k cached tokens). Claude commands take 5-7 s |
| 5. Feedback and polish | **Mostly verified on the PC**: voice, reply modes, spoken yes/no close, Ctrl+Alt+M. Discord mute is on (not yet checked with a friend). **Still to check:** tray (`jarvis run`), Ctrl+Alt+J (heard nothing once), start at logon |
| 6. Tuning and hardening | **Built, tests pass; the tuning itself needs a few days of real use** |

**Version: v1.0.5 "quality foundation" is complete and tagged `v1.0.5`** (CI, timings, `bench`, `selftest`, wake-word overhaul, personal wake detector, clips tools, voice engines from v1.2 work already merged). Next versions, in order: v1.1 faster and sturdier (shorter wait after speaking, instant exact-name opens, "on it" tick, auto-restart, ducking), v1.3 desktop tile (design in `docs/tile-design.md`), v1.4 gaming/music/PC extras, v1.5 conversation and memory, v1.6 briefings, v2.0 beyond the PC. Full list in project memory (roadmap).

**Wake word on Aaron's clips (2026-12-17):** personal detector trained from his recordings (`models/wake/personal.npz`, local only); 70 of 72 wake clips wake, 2 of 142 should-not-wake clips fire. The voice check (`wake.verifier`) is off by default because it turned down real wakes. Retrain after more recordings with `jarvis wake train --max-false-per-hour 15`; try voice-check settings with `jarvis wake bench --verifier-threshold X`. Details in `docs/wake-word.md`. Still untested: Discord chatter and game audio as false-wake sources.

**v1.1 "faster and sturdier" is merged (built in the cloud, not yet checked on the PC):** `record.end_silence_s` 0.5 and single-pass Whisper decoding; instant open/close for exact app, nickname and game names (`offline.exact_intent`, no Claude); soft "thinking" tick before Claude routes (`replies.thinking_tick`); `jarvis run` is now a watchdog (`jarvis/supervisor.py`) that restarts the app (`run --no-restart`) after a crash, and started from a console it relaunches itself with pythonw and exits so closing PowerShell no longer quits Jarvis (`run --foreground` to stay attached); ducking (`[ducking]`, `jarvis/ducking.py`: PC audio dips while listening and while answering, restored exactly, crash-safe via `state/duck.json`). **To check on the PC:** `jarvis bench` (after-speech time), cut-off sentences at 0.5 s, ducking depth and that the reply voice is still clear, kill the app from Task Manager and see it return.

**v1.3 desktop tile is merged** (PR #34: `jarvis/tilebus.py`, `jarvis/tile.py`, `jarvis/tilesettings.py`, `tile/`; contract in `tile/PROTOCOL.md`). The first PC test felt slow, so the **speed pass** (`docs/speed.md`) followed: speech recognition is Parakeet through sherpa-onnx (`[stt] engine`, `jarvis stt download`, about 0.16 s instead of Whisper's 1.9 s). Voicemeeter calls are cached and run on `MixerWorker`. The mic mutes on the first wake frame. A leaked "Jarvis" is stripped from the transcript, and Jarvis listens again if nothing is left. Short speech waits a longer pause. Replies use a voice cache plus ElevenLabs streaming, and the Claude connection is kept warm.

**Test-day fixes (2026-12-18):** "turn the music down" changes Spotify's own volume (`[spotify] music_volume = "spotify"`, or `"mixer"` for the old Voicemeeter AUX channel; Claude gets a `music_volume` tool in percent). Jarvis waits 7 s (was 4 s) for you to start talking after the wake word. The tile now gets pop-up notices for failed commands and for news that wasn't spoken (quiet mode); before, only the yes/no confirm made one. The tile's visualizer now moves with your voice while you give a command and with Jarvis's voice while it answers (`jarvis/levels.py`, only while the tile shows bars). Settings that say they apply at once now do (`tilesettings.apply_live`), and tile settings save from the console again. Chatter heard after a false wake ("Yeah.", "Mm-hmm.", "Oh.": `commands.FILLERS`) counts as nothing heard: Jarvis keeps listening once, then ends with the soft fail chime instead of a Claude call and "Didn't catch that".

**Tile QA pass (2026-12-18):** right-click menu and layout switching fixed, real dock preview, free resizing (one tile that changes form as you drag its edges; smaller/larger buttons step one form), voice control of the tile (`tile` tool: "make the tile smaller", "tile to compact", "hide the widget"), and an end-to-end harness that drives the real tile on Windows (`tile/e2e/`, checklist in `tile/e2e/QA.md`).

**v1.4 extras are merged (2026-12-21, not yet checked on the PC):** `pc` tool (lock, sleep, shutdown/restart and quit game with a spoken yes, switch window, GPU/CPU temperature via LibreHardwareMonitor's web server, `[pc] sensors_url`), `steam_info` (downloads, playtime), `like_song` (Liked Songs or a playlist; needs one `spotify login` for new scopes), `sleep_timer`, and user routines (`[routines]`, `docs/routines.md`). Not done from v1.4: the models still have no "play something like X". Later: tile side docking, YouTube in the music card (discuss first), settings revamp near v2.0.

**v1.5 (2026-12-21, not yet checked on the PC):** `remember`/`forget`/list (`jarvis/memory.py`, `state/memory.json`, only facts that share a word with the command go to Claude), quick answers (each Claude request carries the date and time and the last few exchanges), `habit` tool ("play my usual", "launch what I played last", `jarvis/habits.py`), follow-ups (`[followup]`: after Claude answers a question out loud Jarvis listens `window_s` seconds for another command without the wake word; follow-ups go to Claude only, need two words, and stop on mute). Also merged: YouTube as a second music source (`[music]`, `jarvis/musicsource.py`, `jarvis/tools/browsermedia.py`), tile side docking, liked heart/sleep countdown/Steam download row, temperatures from LibreHardwareMonitor (port 8085) or HWiNFO shared memory. Still to come: v1.6 briefings, v2.0 beyond the PC, settings revamp.

**v1.6 briefings (2026-12-22, built in the cloud, not yet checked on the PC):** reminders ("remind me to ... at ten", said when due, `jarvis/reminders.py`, `state/reminders.json`); a daily briefing spoken in 30-45 s plus a tabbed page (B2 "Black Ice in Redline", `jarvis/briefing/page.html`) in an Edge app window on the second screen; offered once a day the first time you're at the PC ("Your briefing's ready"), held during a game or a call; weekly recap on `weekly_day`. Sources: Open-Meteo (Windows location, else `[briefing] city`), Steam news/wishlist sales (public API, no key), gaming RSS, "because you asked" from your own questions, recap stats sampled while Jarvis runs (`state/briefing/stats.json`). Discord tab is a placeholder. Design and checks: `docs/briefing.md`.

**Next step:** Aaron runs `uv sync` and `jarvis stt download`, then tests the speed pass with the tile (`docs/speed.md`, "Checking it on the PC").

**Discord link (v1.7, built in the cloud 2026-12-22, never run on a real Discord):** `jarvis/discordrpc.py` (Discord's local IPC pipe), `jarvis/discordlink.py` (messages kept in memory only, "wanna game tonight?" asks become reminders and a briefing line, call alert for watched voice channels, `discord` tool: mute/deafen/leave/join/who/messages/friend volume), `jarvis discord login|status|watch`, setup steps and open questions in `docs/discord.md`. Off by default (`[discord] enabled`). Aaron must register a Discord app and authorize it first.

**Crash of 2026-12-21 (heap corruption, 0xC0000374):** traced to the browser card's mixer calls (pycaw/comtypes) being freed on the mic thread; all COM work now runs on one thread and native crashes leave a report in `jarvis.log`. Details in `docs/crashes.md`.

**Settings revamp (2026-12-22, built in the cloud, not yet checked on the PC):** the console's Settings tab has a search bar (Ctrl+F), pages on the left (General, Tile, Wake word, Listening, Speech recognition, Voice, Hotkeys, Music, Apps and games, Audio mixer, Discord, Briefing), "Show advanced", a "Changed" filter, Reset with Undo, and a restart bar with "Restart Jarvis" (exit code 75, `supervisor.RESTART_EXIT`; also in the tray menu). The schema in `jarvis/tilesettings.py` gained `group`, `words` (search words), choice `labels` and defaults read from `jarvis/config.py`, plus follow-ups, browser music, temperature source, wake check and the Discord link settings. Contract: `tile/PROTOCOL.md` section 3. After changing the schema run `uv run jarvis settings schema > tile/ui/src/schema.json` (in Windows PowerShell 5 use `| Out-File -Encoding utf8` instead of `>`).

**Packaging for a friend (2026-12-22, built in the cloud, installer checked only on a CI runner):** `docs/packaging.md`. `packaging/build_bundle.py` stages an allowlist (git-tracked `jarvis/`, lock files, a fresh `config.toml` from `packaging/config.template.toml`, tile, uv) and refuses anything personal (`privacy-terms.txt`, git-ignored `privacy-terms.local.txt`, values from your `config.toml`); `tests/test_packaging.py` runs the same check on every CI run. `packaging/jarvis.iss` (Inno Setup, per-user, no admin) + `install.ps1` (uv sync, voice, Parakeet) + `uninstall.ps1` (`jarvis cleanup --forget-keys`). `.github/workflows/package.yml` builds it and installs/upgrades/uninstalls on a runner; artifact only, no release. `[user] name` replaces "Aaron" in Claude's prompt (empty = "the user"). Never run the installer on Aaron's PC. First-run setup screen: `jarvis setup` (`jarvis/firstrun/`: `setup.py` steps, `server.py` 127.0.0.1 page with token, `page.html`, `catalog.py` known apps); the installer's last page and Start > Jarvis setup open it.

**Web lookups, look-only steps and question history (v1.8, 2026-12-22, built in the cloud, not yet checked on the PC):** `look_up` tool (its own Claude request with only web search, spoken even in quiet mode; `[web]`, about 1 cent a search, `daily_cap` 25), `check` and `recall` are look-only tools whose result goes back to Claude so it can act next ("is this on Spotify? if so play it"; max 3 requests per command), question history in `state/history.json` (`[history]`, `jarvis tool history list|clear`, "forget what I've asked" asks for a yes). Design, safety rules and checks: `docs/web-and-memory.md`. Run `jarvis tool web "..."` first on the PC.

**Starting or restarting Jarvis from a Claude session on the PC (found 2026-12-23):** a Jarvis started from a Remote Control session's shell died with that session (the whole tree, watchdog included, no log line). Start it outside the session through WMI instead, with uv's full path (uv may not be on PATH there; `<repo>` is the repo folder):
`Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine="cmd.exe /c cd /d <repo> && `"$env:LOCALAPPDATA\Microsoft\WinGet\Links\uv.exe`" run jarvis run"; CurrentDirectory='<repo>'}`
To stop the old copy, `Stop-Process -Force` the supervisor first, then its pythonw children and the tile (plain `taskkill` refuses windowless pythonw). Afterwards check `logs/jarvis.log` for "Listening on" and that the supervisor is in no job. Say so first if Aaron may be mid-command; the restart takes about 10 s.

Only one copy may run at a time: `jarvis run` and `jarvis listen` refuse to start if another is running (lock on `state/jarvis.lock`, `jarvis/instance.py`); quit the tray app before `jarvis listen`.

## The PC

- Windows, AMD Ryzen 7 5700X (8 cores / 16 threads), 32 GB RAM, AMD Radeon RX 9060 XT 16 GB.
- **No NVIDIA GPU:** faster-whisper (CTranslate2) only accelerates on CUDA, so speech-to-text runs on the CPU, capped at 4 threads to leave room for games. Fallback if too slow: `stt.model = "base.en"`, or whisper.cpp with its Vulkan build on the AMD GPU.
- Mic: **Fifine** USB mic. Jarvis reads it directly (not through Voicemeeter), so it works when Voicemeeter is closed.
- **Voicemeeter Banana** (5 inputs, 5 outputs):

| Voicemeeter channel | What it is | Config name |
| --- | --- | --- |
| `Strip[0]` Stereo Input 1 | Fifine mic, routed to B1 and B2 (Discord) | `mic` |
| `Strip[3]` Voicemeeter Input (labelled "Spotify") | Windows default device: **all** PC audio, not just Spotify. Routed to A1 + A2 | `pc_audio` |
| `Strip[4]` Voicemeeter AUX Input | Unused now; will become Spotify-only if Aaron moves Spotify's output there | `music` |
| `Bus[0]` A1 | Speakers | `speakers` |
| `Bus[1]` A2 | Headphones | `headphones` |

- Spotify Premium: yes. Steam installed.

## How the code works

```
mic (Fifine, 16 kHz, 80 ms frames)
  -> openWakeWord "hey_jarvis" (+ bare Jarvis)  jarvis/wake.py   WakeWord
  -> record until quiet (Silero VAD)      jarvis/audio.py  SpeechDetector, Endpointer, record_command
     (mic muted for Discord on the first wake frame, ducking, via jarvis/mixerworker.py)
  -> Parakeet (sherpa-onnx) or Whisper    jarvis/stt.py    load_transcriber; router.strip_wake drops a leaked "Jarvis"
  -> fast-path router, else Claude tool call  jarvis/router.py, jarvis/brain.py, jarvis/commands.py
  -> tool executor (Toolbox)                  jarvis/tools/ -> Steam / Spotify / Voicemeeter / media keys / apps
  -> chime or Piper voice reply (smart mode)  jarvis/replies.py, jarvis/speech.py
(all of it driven by jarvis/voiceloop.py; `jarvis run` adds jarvis/tray.py and jarvis/hotkeys.py)
```

| Path | Purpose |
| --- | --- |
| `config.toml` | Every setting. Unknown keys raise an error (catches typos) |
| `jarvis/config.py` | Typed config loading |
| `jarvis/audio.py` | Mic stream (prefers WASAPI with auto-convert, then MME), VAD, endpointing, recording, chimes |
| `jarvis/stt.py` | `load_transcriber`: Parakeet TDT 0.6B v2 int8 via sherpa-onnx (default, model in `models/stt/`, `jarvis stt download`), or faster-whisper (vocabulary as `initial_prompt`; used when Parakeet isn't downloaded) |
| `jarvis/levels.py` | Visualizer bands for the tile: `bands()` per block, `LevelFeed` for Jarvis's voice in step with playback |
| `jarvis/mixerworker.py` | Voicemeeter mic mute and ducking on a background thread (merged requests, timings logged); only unmutes a mic it muted |
| `docs/speed.md` | Where the time went on the PC, what changed, STT comparison, how to check |
| `jarvis/listen.py` | `listen` loop and `wake-test` |
| `jarvis/creds.py` | Keys in Windows Credential Manager via `keyring` (service `jarvis`) |
| `jarvis/commandlog.py` | Every command appended to `logs/commands.jsonl` (for v1.3 habits) |
| `jarvis/fuzzy.py` | Forgiving name matching (games, playlists, apps): "hell divers two" finds "HELLDIVERS™ 2" |
| `jarvis/tools/__init__.py` | `Toolbox`: builds each tool lazily, dispatches by name, and holds the Claude tool definitions |
| `jarvis/tools/steam.py` | VDF parser, library scan, `steam://rungameid/<id>` |
| `jarvis/tools/media.py` | Media keys via `keybd_event`; play/pause checks Spotify's state first when it can |
| `jarvis/tools/spotify.py` | PKCE sign-in (loopback server on 127.0.0.1:8888), playlists, now playing, starting the app when no device, search (songs/artists/albums/playlists, queue), liked songs, top lists, recently played |
| `jarvis/tools/voicemeeter.py` | `voicemeeterlib` behind a two-method `Mixer` interface (get/set by parameter name) |
| `jarvis/tools/apps.py` | `[apps]` whitelist; open without a shell, close with `taskkill /IM` (no `/F`) |
| `jarvis/tools/assistant.py` | Sleep/wake and reply mode |
| `jarvis/tools/cli.py` | `jarvis tool ...` |
| `jarvis/router.py` | Fast path: whole-command regex rules -> `Call(name, args)`. Partial matches go to Claude |
| `jarvis/brain.py` | One Claude request per command (`claude-haiku-5-5`, effort low, cached system + tools). Tool calls come back and are run; no second round trip |
| `jarvis/commands.py` | `CommandHandler.handle(text)`: fast path, else Claude; runs calls; logs to `commands.jsonl` |
| `jarvis/evalset.py` | The 20 phrases for `jarvis eval-router` |
| `jarvis/voiceloop.py` | `VoiceLoop`: wake word or hotkey -> record -> handle -> reply -> spoken yes/no for confirmations. Optional Discord mic mute while recording |
| `jarvis/replies.py` | `plan(mode, outcome)` -> speak and/or chime; `is_yes()` |
| `jarvis/speech.py` | `Speaker`: plays the chosen voice engine; if a cloud one fails it uses the local fallback (cloud retried after 30 s). `VoiceCache` (`state/voicecache/`), `prewarm()` of common lines for cloud voices, streaming playback (`StreamPlayer`) for engines with `stream()` |
| `jarvis/tts/` | Voice engines: `piper.py`, `kokoro.py` (local, models in `models/`, git-ignored), `elevenlabs.py`, `cartesia.py` (cloud, keys in Credential Manager). `__init__.py` has `VoiceState` (choice saved in `state/voice.json`), `resolve()` for spoken names and `PRESETS` |
| `jarvis/tools/voice.py` | `voice` tool: "change your voice to Kokoro / George", "try another voice", "which voice is this" (fast-path rules in `router.py`) |
| `jarvis/reminders.py` | `reminder` tool: add (Claude gives the time as ISO), list, done; due ones said by the voice loop |
| `jarvis/briefing/` | v1.6 briefing: `build.py` (issue + spoken text), `weather.py`, `steamfeed.py`, `news.py`, `stats.py` (recap sampler), `page.py` + `page.html` (page, 127.0.0.1 server, Edge window), `service.py` (daily offer, `briefing` tool), `sample.py`, `cli.py` (`jarvis briefing build|open|say|sample`). See `docs/briefing.md` |
| `jarvis/voicecompare.py` | `jarvis voice compare`: every usable voice saying the same lines, WAVs plus `voice-samples/index.html` |
| `jarvis/tray.py` | pystray icon (colour = state) with Mute listening / Talk now / Quit |
| `jarvis/hotkeys.py` | pynput global hotkeys from `[hotkeys]` |
| `jarvis/startup.py` | Startup-folder shortcut: `pythonw -m jarvis run` at logon (Task Scheduler ONLOGON needs admin, so not used) |
| `jarvis/offline.py` | When Claude can't be reached: "launch/open/close X" and "play X playlist" resolved locally |
| `jarvis/tune.py` | `jarvis tune wake` (threshold from logged scores) and `jarvis tune mishears` (alias suggestions) |
| `jarvis/wake.py` | `WakeWord`: `hey_jarvis` plus optional bare-"Jarvis" head and personal voice check; decides on the score peak (`peak_frames`), returns `Detection`; heads are plain `.npz` (`Head`) |
| `jarvis/wake_train.py`, `jarvis/wake_tools.py` | numpy head training; `jarvis wake bench | train` |
| `jarvis/clips.py`, `jarvis/replay.py` | `jarvis clips record|ambient|list`, `jarvis replay`: your own clips in `clips/` (git-ignored), replayed through the real pipeline |
| `docs/wake-word.md` | Wake-word design, measurements and tuning |
| `jarvis/comthread.py` | The one thread that makes, uses and frees Windows COM objects (browser media controls, pycaw mixer); see `docs/crashes.md` |
| `jarvis/crashlog.py` | faulthandler to `logs/crash.log`; the watchdog copies a crashed process's report into `jarvis.log`. `scripts/crashstack.py` reads a crash dump without a debugger |
| `jarvis/timing.py` | `Stopwatch`: per-stage seconds (`record`, `stt`, `brain`, `tools`, `after_speech`, `reply`, `total`) logged as `timings` in `commands.jsonl` |
| `jarvis/bench.py` | `jarvis bench`: wake/VAD per frame, idle CPU, RAM, startup, Whisper, routing against `BUDGETS`; history in `logs/bench.jsonl`. `--log` summarises real command timings |
| `jarvis/selftest.py` | `jarvis selftest [--online] [--json] [--no-mic]`: PASS/WARN/FAIL for mic, models, keys, Spotify, Steam, Voicemeeter, apps, start at logon, one copy |
| `.github/workflows/ci.yml` | Windows CI on every push/PR: `ruff check`, `mypy`, `pytest` |
| `tests/` | pytest; no hardware needed |

Commands: `uv sync`, `uv run jarvis devices | wake-test | listen | keys | tool ... | do "<command>" | eval-router | bench | selftest`, `uv run pytest`.

Before every PR: `uv run ruff check .`, `uv run mypy`, `uv run pytest -q` (CI runs the same on Windows), then an independent reviewer pass (a separate Claude agent reviews the diff). Claude merges its own PRs once CI is green and sends Aaron a short summary.

## Conventions

- Python 3.11 via uv; dependencies locked in `uv.lock`. Add packages with `uv add`.
- **Every tool runs on its own from the command line** before it's wired to voice (e.g. `uv run jarvis tool steam launch "Helldivers 2"`).
- **Tools are narrow.** No shell, file or URL tool for the model. Apps only from the `[apps]` whitelist, games only by app ID from the installed library, Voicemeeter only the channels named in config.
- **Read state live** (volume from Voicemeeter, song from Spotify) instead of remembering it.
- **Secrets only in Credential Manager.** Never in files, logs, or environment variables. In particular, do not use an `ANTHROPIC_API_KEY` environment variable: Claude Code would pick it up and bill Aaron's coding to the API instead of his subscription.
- One branch and pull request per phase, with tests. Keep `config.toml` comments in plain language; Aaron edits it by hand.

## Verify phase 2 (on the PC)

1. `uv run jarvis devices`: the Fifine shows "matches config".
2. `uv run jarvis wake-test`: "hey Jarvis" scores well above 0.5; talking, music and game audio stay well below. Adjust `wake.threshold`.
3. `uv run jarvis listen` with a game and Discord running: commands transcribe correctly, game names included. "Wait after speaking" should be about 1 s or less.

Note: the speech model downloads from Hugging Face on first run (~250 MB for `small.en`). Not tested yet on real hardware: device opening at 16 kHz, Whisper speed on the 5700X.

## Verify phase 3 (on the PC)

All of these were built and tested here with fakes; none has touched real Steam, Spotify or Voicemeeter yet.

1. `uv run jarvis tool steam list`: every installed game shows up (and no redistributables). `uv run jarvis tool steam find "hell divers"`, then `... steam launch "Helldivers 2"`.
2. `uv run jarvis tool media next` / `pause` with Spotify playing.
3. Spotify: create the developer app (redirect URI `http://127.0.0.1:8888/callback`), `uv run jarvis keys` for the Client ID, then `uv run jarvis tool spotify login`, `... spotify playlists`, `... spotify play "<one of yours>"`, `... spotify now`. Try `play` once with Spotify closed: it should start the app and play.
4. Voicemeeter: `uv run jarvis tool vm status` should show plausible gains. `... vm volume pc_audio --change -3`, `... vm mute mic on` (check Discord), `... vm output headphones`. Not verified: that voicemeeterlib's `login()` behaves with Banana already open (it is only called when the process is running, so Jarvis never starts Voicemeeter itself).
5. Add an app to `[apps]`, then `uv run jarvis tool app open <name>` and `... app close <name>`.

Design notes for phase 3 as built:
- `set_volume` takes `{target, mode: change|level, db}`; gains are clamped to -60..+12 dB.
- `output` toggles A1/A2 (derived from the `speakers`/`headphones` bus numbers) on the `pc_audio` and `music` strips only; the mic strip is never touched.
- Playlists: names in `[spotify.playlists]` win, then the user's own/followed playlists by fuzzy name. Values may be share links.
- `close_app` returns `needs_confirmation` until called with `confirmed=True`; phase 5 asks out loud.
- The refresh token is stored as `spotify_refresh_token` under service `jarvis` (see `creds.INTERNAL`); `jarvis keys` doesn't prompt for it.

## Phase 3: tools (original spec)

| Tool | Behaviour | Implementation notes |
| --- | --- | --- |
| `launch_game(name)` | Start an installed Steam game | Parse `libraryfolders.vdf` + each library's `appmanifest_*.acf` for names and app IDs; fuzzy-match (plus `[games.aliases]`); open `steam://rungameid/<id>` |
| `media(action)` | play, pause, next, previous | Windows media keys; works with Spotify without the API |
| `play_playlist(name, shuffle)` | Play a saved playlist | Spotify Web API: set shuffle, then start playback with `context_uri=spotify:playlist:<id>`. If no active device, launch the desktop app, wait for it, transfer playback |
| `now_playing()` | Say song and artist | Spotify currently-playing endpoint |
| `set_volume(target, change or level)` | Change gain in dB | `voicemeeterlib` (Voicemeeter Remote API); targets from `[voicemeeter]` |
| `mute(target, on/off)` | Mute a channel | Same. `mute(mic)` mutes the Fifine for Discord; Jarvis still hears it |
| `output(speakers / headphones / both)` | Switch where sound plays | Toggle A1/A2 on `pc_audio` and `music` strips |
| `open_app(name)` / `close_app(name)` | Whitelisted apps only | Closing requires a spoken yes (phase 5) |
| `assistant(action)` | sleep, wake, quiet mode, talk to me | Internal state |

**Spotify specifics:**
- Auth with **PKCE** (Client ID only, no client secret). Redirect URI `http://127.0.0.1:8888/callback` (Spotify no longer accepts `localhost`). Scopes: `user-modify-playback-state user-read-playback-state playlist-read-private`. Store the refresh token in Credential Manager, not a cache file.
- Since Spotify's November 2024 API change, new apps **can't read** Spotify-owned playlists like Discover Weekly, but can still **play** them by ID. The ID goes in `[spotify.playlists]`.

**Music search and listening history (added 2026-12-17):**
- Tools `play_music(query, kind, shuffle, queue)`, `play_my_music(source liked|top|recent, shuffle)`, `my_listening(kind recent|top_artists|top_tracks, period month|half_year|all_time)`. Fast path: "play my liked songs" and similar.
- Extra scopes `user-library-read user-top-read user-read-recently-played`. A token from before that gets "Insufficient client scope"; Jarvis then says to run `spotify login` again.
- Spotify's 2026 API limits: search `limit` is at most 10 (we use 5) and takes `best_match=true`, which returns at most one item in `best_match.items`; we fall back to the first result of the first type. One play request takes at most 100 track URIs, so liked songs are shuffled locally and the first 100 are played (Spotify's own shuffle is turned off so the first song is random too). Recommendations, related artists and audio features are gone for new apps, so there is no "play something like X".
- Search results are always spoken ("Playing X by Y") so a mishearing is obvious. CLI: `jarvis tool spotify search|mine|stats` (`search --dry-run` only shows the pick).

## Verify phase 4 (on the PC)

1. `uv run jarvis keys` with the Claude Console key (personal account, spend limit set).
2. `uv run jarvis eval-router`: all 20 should pass. `--offline` runs only the fast-path ones. Each Claude phrase costs a fraction of a cent.
3. `uv run jarvis do "fire up hell divers"` runs a typed command end to end. Check `logs/commands.jsonl`: `usage.cache_read_input_tokens` should be non-zero from the second Claude command on. If it stays 0, the prompt is under Haiku's minimum cacheable size; that only costs a little more.
4. `uv run jarvis listen` now acts on commands and plays the ok/fail chime.

As built: Claude never sees a `confirmed` argument for `close_app`, so it can't skip the confirmation. While asleep, everything except "wake up" is ignored (and Claude isn't called). Installed game names are added to the system prompt so misheard names land.

## Phase 4: brain and router (original spec)

- **Fast path first:** keyword patterns for skip, pause, resume, volume up/down, mute and output switching. No API call, about 1 s total.
- **Everything else goes to Claude:** model `claude-haiku-5-5` with tool calling, using only the phase 3 tools. Use prompt caching on the system prompt and tool definitions.
- Expected cost: about $0.0003–0.0006 per command. Key from Aaron's **personal** Claude Console account (spend limit set there).
- Log tool name, arguments and result in `commands.jsonl` (replace `outcome="transcribed_only"`).
- Done when: 20 test phrases, half loosely worded, all pick the right tool.

## Verify phase 5 (on the PC)

1. `uv run jarvis voice download` (needs Hugging Face access, ~60 MB), then `uv run jarvis voice test`. Change `replies.voice` to try others.
2. `uv run jarvis listen`: "what's playing" is spoken; "skip" just chimes; "quiet mode" then "what's playing" only chimes; "talk to me" speaks everything.
3. Add an app to `[apps]`, say "close <app>", answer "yes" (and another time "no").
4. Hotkeys: Ctrl+Alt+M mutes listening, Ctrl+Alt+J starts a command without the wake word, also inside a full-screen game.
5. Set `discord.mute_mic_while_listening = true` and check with a friend that the command isn't heard after "hey Jarvis".
6. `uv run jarvis run`: tray icon appears (green listening, yellow working, grey muted, blue asleep, red error). Then `uv run jarvis startup install`, log off and on, and play an evening. `uv run jarvis startup remove` undoes it.

Piper synthesis verified on the PC 2026-12-17. Run `jarvis startup install` from Aaron's own terminal: the Claude desktop app may keep its own private copy of %APPDATA%, so a shortcut it creates might never be seen by Windows.

## Phase 5: feedback and polish (original spec)

- **Replies, smart mode by default:** a chime for routine actions; Piper TTS speech only when there's news ("Didn't catch that", "Spotify isn't open, starting it", song names). Modes `smart` / `quiet` / `talkative`, switchable by voice ("quiet mode", "talk to me").
- Tray icon (pystray) showing listening / muted / working; hotkey to mute listening; push-to-talk fallback.
- Discord: the Fifine goes to Discord, so friends hear "hey Jarvis". Offer an option to mute the mic in Voicemeeter for the seconds Jarvis is listening.
- Start at logon with `pythonw`, no console window (as built: a Startup-folder shortcut).
- Done when: it runs from logon for a full evening of gaming without a restart.

## Phase 6 as built

- **Offline:** fast-path commands never needed the internet. When Claude fails (no internet, key problem), "launch/start/fire up X", "open/close <app>" and "play X playlist" are resolved locally before giving up. Claude's connect timeout is 2.5 s so a dead connection is noticed quickly.
- **Errors aloud:** every tool failure is a short sentence (Voicemeeter isn't running, I can't reach Spotify/Claude, Spotify wasn't open so I started it). A crashing command plays the fail chime and the loop carries on. If the mic disappears (no audio for 10 s or it won't open), Jarvis says so once, retries with back-off up to 30 s, and says when it's back; the tray turns red meanwhile.
- **Whisper:** installed game names (most recently played first, `[stt] max_game_names`) are added to the vocabulary prompt. Common silence hallucinations ("Thank you.", "you") count as nothing heard.
- **Tuning tools:** `uv run jarvis tune wake` compares wake scores of real commands with likely false triggers in `commands.jsonl` and suggests `[wake] threshold`. `uv run jarvis tune mishears` lists game names that failed to match, with a ready-to-paste `[games.aliases]` line.

To do on the PC: use it for a few evenings, then run both tune commands and adjust `config.toml`.

## Phase 6: tuning and hardening (original spec)

Tune the wake threshold against real false triggers. Handle errors aloud: Voicemeeter closed, no Spotify device, no internet (fast-path commands must still work offline). Add game nicknames for names Whisper mishears.

## Improvements backlog (found during setup, 2026-12-17)

1. **Speed:** after you stop talking, ~0.7 s endpoint wait + ~1.7 s Whisper `small.en` on the CPU. Try `stt.model = "base.en"` or shorter endpoint silence. Claude-routed commands add 4-7 s; measure Claude vs Spotify time and trim.
2. **Fast path for exact app and game names:** "open Notepad++" went to Claude (3.9 s). Whole-command "open/close/launch <exact whitelisted name or nickname>" can skip Claude.
3. **Push-to-talk:** Ctrl+Alt+J gave "no command heard" once; maybe wait longer for speech to start after the hotkey (also after the wake word, where two wakes heard nothing).
4. **Auto-restart:** if `jarvis run` crashes it stays off until next sign-in. Add a watchdog or restart loop.
5. ~~Wake scores in `listen` printed the first frame over threshold~~ Fixed in v1.0.5: the loop now waits for the peak and logs it (`wake_score`), see `docs/wake-word.md`.
6. **Voice:** try other Piper voices/qualities (`replies.voice`) once Aaron says what he wants (deeper, American, faster).

## After v1: conversation and memory

1. **v1.1 Follow-ups:** keep the last few exchanges for about 60 s; listen 5–8 s after each reply without the wake word.
2. **v1.2 Long-term facts:** `remember`, `forget`, `list memories` tools; local SQLite (git-ignored); saved only when Aaron says "remember"; keep it to about 50 facts; only relevant facts sent to Claude.
3. **v1.3 Habits:** plain code over `commands.jsonl`: last game played, usual playlist by time of day, common volume levels. Enables "launch what I played last" and "play my usual".

## Reply voice engines (v1.2)

- `[replies] engine` = piper | kokoro | elevenlabs | cartesia; `fallback` = piper | kokoro | none (must work offline); per-engine voices in `[replies.voices]`. `jarvis voice download [piper|kokoro]`, `voice set <name>`, `voice list elevenlabs|cartesia`, `voice compare`, `voice test`.
- Cloud keys are optional (`creds.OPTIONAL`; `jarvis keys` lets you skip them). Cartesia needs a voice id from `voice list cartesia`; ElevenLabs defaults to the premade George voice id. Cartesia's `Cartesia-Version` header is a dated constant in `tts/cartesia.py`.
- Kokoro uses `kokoro-onnx` with the int8 model (~90 MB) on 4 CPU threads; about 3x real time on the cloud sandbox. Not yet measured on the PC: `jarvis bench` now reports `tts_s`.
- Not verified against the live ElevenLabs and Cartesia services (request shapes follow their docs and are unit tested).

## Expected resource use (not yet measured on the PC)

Idle: about 1–2% CPU (wake-word model measured at ~2.6 ms per 80 ms frame), 1–1.5 GB RAM with Whisper loaded, no GPU. Per command: a 0.3–1 s burst on 4 threads.

## Open items

- Aaron to move Spotify's output to Voicemeeter AUX Input (Windows volume mixer) for separate music volume. Undecided.

## Gotchas already found

- `openwakeword` is pinned to 0.4.x: that version bundles the `hey_jarvis` and Silero models. 0.6 downloads them at runtime and pulls `tflite-runtime` on Linux.
- openWakeWord's feature window still contains "jarvis" right after it fires; `WakeWord.start_cooldown()` resets it and ignores detections for `cooldown_s`.
- onnxruntime warns about CUDA on this AMD machine; the warning is suppressed in `WakeWord`.
- The Fifine likely runs at 44.1 or 48 kHz; WASAPI `auto_convert=True` lets Windows resample to 16 kHz. If opening fails, MME is the fallback.
