# Wake word

How Jarvis wakes, how it was measured, and how to tune it. Numbers below are from
synthetic voices (Kokoro TTS, 28 voices x several phrases, a few speeds, with and
without noise), measured in the cloud on 2026-12-17. Real-mic numbers come from
`uv run jarvis wake bench` on your own clips.

## What wakes it

| Phrase | Detector | Measured wake rate |
| --- | --- | --- |
| "hey Jarvis", "okay Jarvis", "yo Jarvis" | openWakeWord `hey_jarvis`, threshold 0.35 | 98-100%, also quiet (-30 dB) and noisy (10 dB SNR) |
| "Jarvis" alone | small extra head (`jarvis/wake_data/jarvis_bare_v1.npz`), threshold 0.6 | ~93%, up from ~70% with `hey_jarvis` alone |

Near-homophones ("hey Jarvan", "hey Travis", the LoL champion Jarvan) wake it
about 8-11% of the time whatever the threshold; only a voice check (below) can
tell them apart from you, and then only for other voices.

The bare "Jarvis" head reads the same openWakeWord features (about 0.1 ms per
frame). It was trained on synthetic voices only (`jarvis/wake_train.py`;
held-out voices: 100% recall, 3-10% of negative clips fired at some frame).
`bare_jarvis = false` in `[wake]` turns it off.

## Deciding on the peak

openWakeWord scores rise over a few frames. Jarvis waits `peak_frames` (2, i.e.
160 ms) after the first crossing, then reports the peak. Audio heard meanwhile is
handed to the recorder, so the start of a fast command isn't lost. This is also
the fix for `listen` printing 0.38-0.50 where `wake-test` showed 0.96-1.00: the
first frame over the threshold was printed, not the peak. `commands.jsonl` now
has `wake_score` (peak), `wake_first`, `wake_phrase` and, with a voice check,
`wake_verifier`.

## What the first real clips showed (2026-12-17)

Synthetic voices overstated everything except plain "hey Jarvis". On Aaron's Fifine
(48 clips, three recorded styles): "hey Jarvis" 13/14, plain "Jarvis" 3/12, "okay Jarvis"
1/8, overall 19/36; the bundled "Jarvis" head scored under 0.2 on his voice. The
bundled head is therefore only a starting point: `jarvis wake train` fine-tunes it on
your wake clips and installs the result as `models/wake/personal.npz` (replacing the
bundled head and its threshold) only if held-out clips still wake and your other
speech doesn't trigger it.

## Your clips and your voice check

```
uv run jarvis clips record     # about 10 minutes; saved in clips/ (git-ignored, never uploaded)
uv run jarvis wake bench       # does each clip wake? by phrase and style, plus threshold sweeps
uv run jarvis wake train       # trains a voice check; refuses to install it if it would miss you
uv run jarvis replay           # "hey Jarvis, <command>" clips through wake word, Whisper and the router
```

The voice check (`models/wake/verifier.npz`, git-ignored) runs only after a
detector fires and rejects wakes that don't sound like you; rejections are logged
as `wake_rejected`. It needs at least 30 moments in your other clips that look like
the wake word (sound-alikes, other voices) to learn from, otherwise `wake train`
skips it, and it is installed only if it keeps at least 95% of held-out wake
windows. `verifier = false` turns it off.

Not covered yet: Discord chatter and game audio as false-wake sources. Record
those in `clips/other/` later and run `wake bench`.

## The word check after a wake (2026-12-21)

The wake-word model hears a sound shape, so whistles, noises and sound-alike words can
set it off, and a false wake used to mute your mic at once. Now, after a wake, the
speech recognizer (Parakeet) listens to the last 1.3 s of audio and the wake is
dropped, with no chime and no mute, unless a word in it sounds like "Jarvis"
(`jarvis/wakecheck.py`, `[wake] check`, `check_window_s`, `check_match`). The mic is
muted only after the check passes; friends may hear about 0.15 s more of the start of
"hey Jarvis". It is skipped when Whisper is the recognizer (too slow) and for the
hotkey. Drops are logged as `wake_rejected` with the heard text (`wake_check`).

Measured on the clips in `clips/` (78 wakes fired; window ending at the decision frame):

| | result |
| --- | --- |
| time added | about 0.14 s (one Parakeet decode of 1.3 s of audio) |
| real wakes kept | 65 of 72 (90%) at 1.3 s; 67 of 72 (93%) if it also waits 0.16 s for more audio |
| the 6 clips that falsely woke | 2 dropped; "Jarvan", "Jarvik" and "hey Travis" still pass (Parakeet hears them as "Jarvis" too) |
| 142 clips that should not wake, judged at their loudest point | 134 dropped (94%) |
| 38 synthetic whistles, noise, clicks and hums | all 38 dropped (0 heard as "Jarvis"), though the detector fired on 1 |

Real wakes it loses are mostly bare "Jarvis" that Parakeet hears as "Joe" or "Draws".
Say it again, or turn it off with `check = false`. Real whistles and game audio are
not in the clips yet; record some in `clips/other/` and re-check.
