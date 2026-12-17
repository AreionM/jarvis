# Jarvis

A wake-word voice assistant for my Windows desktop: say "hey Jarvis" and a command to control Steam, Spotify, Voicemeeter and apps.

Status: **phase 2**, the listening loop. It hears the wake word, records your command and prints what it heard. It doesn't act on anything yet.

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

## Keys

API keys are stored in Windows Credential Manager, never in files or environment variables:

```powershell
uv run jarvis keys
```

It asks for the Claude API key and the Spotify Client ID with hidden input. Phase 2 doesn't need either yet.

## Layout

| Path | What it is |
| --- | --- |
| `config.toml` | All settings: mic, wake word, speech model, Voicemeeter channels, playlists, apps |
| `jarvis/audio.py` | Mic capture, wake word, voice detection, recording, chimes |
| `jarvis/stt.py` | Speech-to-text (faster-whisper on the CPU) |
| `jarvis/listen.py` | The phase 2 loop and the wake-word test |
| `jarvis/creds.py` | Key storage in Credential Manager |
| `jarvis/commandlog.py` | Local command history (`logs/commands.jsonl`) |
| `jarvis/tools/` | Actions, from phase 3 |
| `tests/` | `uv run pytest` |

`logs/` and downloaded models are git-ignored and stay on this PC.
