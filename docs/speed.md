# Speed: making Jarvis feel instant

Written after the first desktop-tile test on the PC (2026-12-18), which felt slow, didn't
mute the microphone in time, and often heard "Jarvis" as part of the command. This page
records what was measured, what changed, and how to check it.

## What the PC logs showed

Twelve commands, five of them failed.

| Where the time went | Cost |
| --- | --- |
| Whisper `small.en` on the CPU | 1.8-2.0 s on every command, however short. Whisper always processes a 30-second window |
| `voicemeeter_running()` ran `tasklist` before each Voicemeeter call | about 0.48 s per call and 4-6 calls per command, so 2-3 s in total. The microphone mute landed about 1 s late |
| ElevenLabs reply | about 3.3 s before the first sound, because the whole reply was downloaded before playing |
| First Claude command after a start | 26 s (a cold connection, then a retry) |
| "Jarvis" ... pause ... command | the audio heard while the wake word peaked counted as the command starting, so the pause after "Jarvis" ended the recording. The transcript was just "Jarvis" and the answer "Didn't catch that" |
| "Just play my Spotify", "Just pause the music" | not on the fast path, so they went to Claude (4-7 s) |

`after_speech` (from when you stop talking until the action) measured 2.3-3.5 s.

## What changed

| Fix | Where | Effect |
| --- | --- | --- |
| Voicemeeter running check uses a Toolhelp snapshot, cached for 5 s. The Remote API login stays open | `jarvis/tools/voicemeeter.py` | A warm call is a few ms instead of about 0.5 s |
| `MixerWorker`: mic mute and ducking run on a background thread, merged and in order | `jarvis/mixerworker.py`, `jarvis/voiceloop.py` | The audio loop never waits on Voicemeeter |
| The mic mutes on the first frame over the wake threshold (`WakeWord.on_candidate`), not after the peak wait. It unmutes as soon as recording ends, so friends hear you during the reply. A mic you muted yourself stays muted | `jarvis/wake.py`, `jarvis/voiceloop.py` | Discord hears at most the wake word |
| Ducking is restored when recording ends, before the command runs | `jarvis/voiceloop.py` | "Turn it down" works from the real level, not the ducked one |
| The pre-roll (the tail of "Jarvis") is kept but no longer counts as speech starting. While you've said less than `short_speech_s` (0.6 s), the end-of-speech pause is `short_end_silence_s` (0.75 s; not used for the yes/no answer) | `jarvis/audio.py`, `[record]` | A pause after "Jarvis", or "play... Helldivers", doesn't cut you off. Longer commands still end after 0.5 s |
| `strip_wake()` removes a leading "hey/okay Jarvis" from the transcript. If nothing is left, Jarvis listens once more | `jarvis/router.py`, `jarvis/voiceloop.py` | No more "Didn't catch that" for "Jarvis ... (pause) ... skip" |
| Parakeet TDT 0.6B v2 (int8, sherpa-onnx) replaces Whisper | `jarvis/stt.py`, `[stt] engine`, `jarvis stt download` | About 0.15-0.2 s per command instead of about 1.9 s |
| Voice cache, prewarmed common lines, ElevenLabs streaming | `jarvis/speech.py`, `jarvis/tts/elevenlabs.py`, `jarvis/tts/stretch.py` (`StreamStretcher`) | A repeated line plays at once. A new one starts after about 0.25 s of audio instead of after all of it |
| Claude connection warmed with a free token count, at start and while you speak after the wake word (if idle for over a minute) | `jarvis/brain.py`, `jarvis/commands.py` | No cold-connection cost on the first Claude command |
| Casual openers stripped ("just", "can you", "go ahead and", "... for me"); "play my Spotify" means resume | `jarvis/router.py` | More commands skip Claude |

## Speech recognition comparison

Run in the cloud sandbox on 4 CPU threads, with 18 synthetic commands (Kokoro voices,
about 1.8 s each) that include game names:

| Engine | Time per command | Word errors | Peak RAM | Notes |
| --- | --- | --- | --- | --- |
| Parakeet TDT 0.6B v2 int8 | 157 ms | 5 / 68 | 857 MB | Errors are game-name spellings ("Haldevers 2", "Baldiers Gate 3") that fuzzy matching still finds. "Notepad++" comes out as "Notepad" |
| Moonshine base int8 | 119 ms | 10 / 68 | 385 MB | Heard "mute my mic" as "knew my mic" |
| Whisper base.en int8 (ONNX, no prompt) | 167 ms | 3 / 68 | 397 MB | "Haldevas 2" fuzzy-matches "Hades II", the wrong game |
| Whisper small.en (faster-whisper, on the PC) | about 1.9 s | - | - | Measured on the Ryzen 7 5700X |

Parakeet's hotword boosting needs a BPE vocabulary that the model doesn't ship with, so
it isn't used. Game names rely on fuzzy matching and `[games.aliases]`.

## A full flow, end to end (cloud sandbox)

Synthetic "hey Jarvis" / "Jarvis", then a pause of 0-1.2 s, then a command. Each clip
went through the real wake word, Silero VAD, the endpointer, Parakeet and the router:

```
gap 0.8s | heard 'Launch Heldiverse 2.'       | stt 158 ms | after speech ~658 ms
gap 0.0s | heard 'Just pause the music.'      | stt 141 ms | after speech ~641 ms | media pause
gap 1.0s | heard 'Skip this song.'            | stt 141 ms | after speech ~641 ms | media next
gap 0.4s | heard 'Mute my mic.'               | stt 117 ms | after speech ~617 ms | mute mic
gap 1.2s | heard 'Turn the music down a bit.' | stt 173 ms | after speech ~673 ms | music -1.5 dB
```

"Jarvis" never reached the transcript, and none of the clips needed the second listen.
The pause after the wake word didn't end a recording. `after_speech` went from 2.3-3.5 s
to about 0.65 s, most of which is the 0.5 s end-of-speech pause.

## Checking it on the PC

1. `uv sync`, then `uv run jarvis stt download`, once (about 480 MB).
2. `uv run jarvis selftest`: "Speech recognition" should say Parakeet, with 1 s of audio in well under a second.
3. `uv run jarvis bench`: `stt_s` should be under 0.5 and `after_speech_s` under 1.2.
4. `uv run jarvis stt test`: say commands and read back the text and the milliseconds.
5. Use it with Discord: friends should hear "Jarvis" at most, never the command.
6. Logs: `Mic muted in N ms` and `Ducked PC audio in N ms` lines in the log. In `logs/commands.jsonl`, `heard_raw` shows where a leading "Jarvis" was removed, and `relistened` shows the second listen.

Budgets in `jarvis/bench.py`: `stt_s` 0.5 s and `after_speech_s` 1.2 s.
