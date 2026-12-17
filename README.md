# Jarvis

A wake-word voice assistant for my Windows desktop: say "hey Jarvis" and a command to control Steam, Spotify, Voicemeeter and apps.

Status: **phase 6** (all v1 phases built; to be verified on the PC). Say "hey Jarvis" and a command: fixed phrases (skip, pause, volume, mute, speakers/headphones) run instantly without the internet; anything else goes to Claude, which picks the tool. Routine actions chime; news and problems are spoken. It can run from logon with a tray icon.

## Setup (once)

Requires [uv](https://docs.astral.sh/uv/) (`winget install --id astral-sh.uv -e`). uv installs the right Python by itself.

```powershell
cd D:\Projects\Jarvis
uv sync
```

## Try it

```powershell
uv run jarvis devices     # list mics; the Fifine should say "matches config"
uv run jarvis wake-test   # live wake-word scores, for tuning the threshold
uv run jarvis listen      # say "hey Jarvis, launch Helldivers" and see what it heard
```

The first `listen` run downloads the speech model (about 250 MB) into your user cache. After that it works offline.

Each command prints how long transcription took and how long you waited after you stopped talking. Every command is also appended to `logs/commands.jsonl`.

### What to check in phase 2

1. `wake-test`: "hey Jarvis" scores well above the threshold (0.5); talking, music and game audio stay well below it.
2. `listen`: commands come out right, including game names, with a game and Discord running.
3. The "wait after speaking" time is around a second or less.

If Jarvis wakes by itself, raise `wake.threshold` in `config.toml`. If it misses you, lower it. If transcription is slow, try `stt.model = "base.en"`.

## Everyday use

```powershell
uv run jarvis voice download     # once: the spoken-reply voice (about 60 MB)
uv run jarvis run                # tray icon, no console window
uv run jarvis startup install    # start at logon (remove: uv run jarvis startup remove)
```

- **Replies:** "quiet mode" for chimes only, "talk to me" to hear everything, "normal mode" to go back.
- **Hotkeys** (change them in `config.toml`): Ctrl+Alt+M stops/starts listening, Ctrl+Alt+J starts a command without saying "hey Jarvis".
- **Closing apps** asks "Close Discord?" first; say yes or no.
- **Discord:** `mute_mic_while_listening = true` under `[discord]` (on) mutes your mic while Jarvis records, so friends don't hear your commands.
- **One copy at a time:** quit the tray app before running `jarvis listen` in a terminal, or both will answer.

## Tuning (after a few days of use)

```powershell
uv run jarvis tune wake       # suggests a wake-word threshold from your history
uv run jarvis tune mishears   # game names it couldn't find, with alias lines to paste
```

Without internet, volume, media, mute and speaker/headphone commands still work, and so do simple "launch <game>" and "open <app>" commands.

## Commands without the mic

```powershell
uv run jarvis do "turn the music down a lot"   # runs a typed command as if spoken
uv run jarvis eval-router                      # 20 test phrases; needs the Claude key
uv run jarvis eval-router --offline            # only the ones that don't need Claude
```

## Tools (phase 3)

Each action works on its own before it's wired to voice:

```powershell
uv run jarvis tool steam list                    # installed games
uv run jarvis tool steam launch "helldivers 2"   # names are matched loosely
uv run jarvis tool media next                    # play, pause, next, previous
uv run jarvis tool spotify login                 # once, opens the browser
uv run jarvis tool spotify play "discover weekly"
uv run jarvis tool spotify now
uv run jarvis tool spotify search "dead presidents j cole" --dry-run   # show what it would pick
uv run jarvis tool spotify search "j cole" --kind artist --shuffle
uv run jarvis tool spotify search "middle child" --queue
uv run jarvis tool spotify mine liked             # liked songs (also: top, recent)
uv run jarvis tool spotify stats top_artists --period all_time   # also: recent, top_tracks
uv run jarvis tool vm status                     # Voicemeeter gains and mutes
uv run jarvis tool vm volume pc_audio --change -3
uv run jarvis tool vm mute mic on
uv run jarvis tool vm output headphones
uv run jarvis tool app open discord              # only apps listed in config.toml
```

Jarvis only touches what `config.toml` names: the five Voicemeeter channels, apps under `[apps]`, and games that are actually installed.

## Keys

API keys are stored in Windows Credential Manager, never in files or environment variables:

```powershell
uv run jarvis keys
```

It asks for the Claude API key and the Spotify Client ID with hidden input. For Spotify, create an app in the Spotify Developer Dashboard with the redirect URI `http://127.0.0.1:8888/callback`, store its Client ID here, then run `uv run jarvis tool spotify login` once. The sign-in is saved in Credential Manager too. Jarvis asks Spotify for permission to control playback and read your playlists, liked songs, top artists and songs, and recently played. If you signed in before those last three were added, run `login` again.

By voice, that means things like "play Dead Presidents", "put on some Kendrick", "play the album Forest Hills Drive", "add Middle Child to the queue", "play my liked songs", "what have I been listening to" and "who are my top artists this year". When Jarvis searches, it says what it picked, so a mishearing is obvious.

## Layout

| Path | What it is |
| --- | --- |
| `config.toml` | All settings: mic, wake word, speech model, Voicemeeter channels, playlists, apps |
| `jarvis/audio.py` | Mic capture, wake word, voice detection, recording, chimes |
| `jarvis/stt.py` | Speech-to-text (faster-whisper on the CPU) |
| `jarvis/listen.py` | The phase 2 loop and the wake-word test |
| `jarvis/creds.py` | Key storage in Credential Manager |
| `jarvis/commandlog.py` | Local command history (`logs/commands.jsonl`) |
| `jarvis/tools/` | Actions: Steam, Spotify, Voicemeeter, media keys, apps |
| `jarvis/router.py` | Fixed phrases handled without Claude |
| `jarvis/brain.py` | Claude picks the tool for everything else |
| `jarvis/commands.py` | Ties the two together and logs each command |
| `tests/` | `uv run pytest` |

`logs/` and downloaded models are git-ignored and stay on this PC.
