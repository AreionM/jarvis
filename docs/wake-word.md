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
