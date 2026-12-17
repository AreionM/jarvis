"""Your own voice clips, for testing and tuning Jarvis without a live session.

`jarvis clips record` walks you through short prompts and saves each take as a
16 kHz WAV under clips/ (git-ignored: your voice never goes in the public repo):

    clips/wake/     the wake word on its own ("hey Jarvis", "Jarvis", "okay Jarvis")
    clips/other/    normal talk and sound-alikes that must NOT wake Jarvis
    clips/commands/ "hey Jarvis, <command>" for the replay bench
    clips/manifest.jsonl   one line per clip: file, kind, what was said

`jarvis wake bench` and `jarvis wake train` use wake/ and other/ (commands/
count as wake clips too); `jarvis replay` runs commands/ through the whole
pipeline. You can also drop in your own WAVs and add manifest lines by hand.
"""

from __future__ import annotations

import json
import os
import random
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from .config import PROJECT_ROOT

CLIPS_DIR = Path(os.environ.get("JARVIS_CLIPS_DIR") or PROJECT_ROOT / "clips")  # the env var is for tests
SAMPLE_RATE = 16_000
KINDS = ("wake", "other", "commands")


@dataclass
class Clip:
    file: str  # relative to the clips folder, with forward slashes
    kind: str  # wake | other | commands
    text: str  # what was said
    style: str = ""  # how: normal, quiet, far, fast...
    extra: dict = field(default_factory=dict)

    def path(self, root: Path | None = None) -> Path:
        return (root or CLIPS_DIR) / self.file

    @property
    def wakes(self) -> bool:
        """Should this clip wake Jarvis?"""
        return self.kind in ("wake", "commands")


def write_wav(path: Path, audio: np.ndarray) -> None:
    from scipy.io import wavfile

    path.parent.mkdir(parents=True, exist_ok=True)
    wavfile.write(path, SAMPLE_RATE, audio.astype(np.int16))


def read_wav(path: Path) -> np.ndarray:
    """16 kHz mono int16. Other rates and stereo are converted."""
    from scipy.io import wavfile

    rate, data = wavfile.read(path)
    if data.ndim > 1:
        data = data.mean(axis=1)
    if data.dtype.kind == "f":
        data = data * 32767
    elif data.dtype == np.int32:
        data = data / 65536
    elif data.dtype == np.uint8:
        data = (data.astype(np.float64) - 128) * 256
    if rate != SAMPLE_RATE:
        from scipy.signal import resample_poly

        g = np.gcd(rate, SAMPLE_RATE)
        data = resample_poly(data.astype(np.float64), SAMPLE_RATE // g, rate // g)
    return np.clip(data, -32768, 32767).astype(np.int16)


def load_manifest(root: Path | None = None) -> list[Clip]:
    """Clips listed in manifest.jsonl, plus any WAV in wake/ other/ commands/ that isn't listed."""
    root = root or CLIPS_DIR
    clips: list[Clip] = []
    seen: set[str] = set()
    manifest = root / "manifest.jsonl"
    if manifest.exists():
        for line in manifest.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                d = json.loads(line)
                clip = Clip(d["file"], d["kind"], d.get("text", ""), d.get("style", ""), d.get("extra", {}))
            except (json.JSONDecodeError, KeyError, TypeError):
                continue
            if clip.path(root).exists() and clip.file not in seen:
                clips.append(clip)
                seen.add(clip.file)
    for kind in KINDS:
        for p in sorted((root / kind).glob("*.wav")):
            rel = f"{kind}/{p.name}"
            if rel not in seen:
                clips.append(Clip(rel, kind, ""))
                seen.add(rel)
    return clips


def add_to_manifest(clip: Clip, root: Path | None = None) -> None:
    root = root or CLIPS_DIR
    root.mkdir(parents=True, exist_ok=True)
    with (root / "manifest.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(asdict(clip), ensure_ascii=False) + "\n")


def next_name(root: Path, kind: str) -> str:
    folder = root / kind
    folder.mkdir(parents=True, exist_ok=True)
    n = 1 + max((int(p.stem) for p in folder.glob("*.wav") if p.stem.isdigit()), default=0)
    return f"{kind}/{n:04d}.wav"


# ---------------------------------------------------------------------------
# What to record
# ---------------------------------------------------------------------------

WAKE_PHRASES = ["hey Jarvis", "Jarvis", "okay Jarvis", "yo Jarvis"]
STYLES = {
    "normal": "your normal voice",
    "quiet": "quietly, like someone's asleep nearby",
    "far": "leaning back, about an arm's length further from the mic",
    "fast": "quickly, like mid-game",
    "loud": "a bit louder, over game noise",
    "room": "from where you'd really call out in your room, as if Jarvis is across it",
    "room-sofa": "from the furthest spot you'd ever call from, speaking up a little",
}
OTHER_TEXTS = [
    "hey, are you there", "I'll revive you, hold on", "drop the shield and push left", "nice shot, he's one hit",
    "my mic was muted, sorry", "let's queue up another round", "I need ammo over here", "good game everyone",
    "service is really slow tonight", "I'm nervous about this one", "the harvest event starts tomorrow",
    "hey Travis", "Jarvan is in the jungle", "pass me that jar", "hey Siri", "okay Google",
    "turn that up a bit", "what time is it", "I'm going to grab a drink", "one more match and I'm done",
]


@dataclass
class Prompt:
    kind: str
    text: str
    style: str
    case: str | None = None  # evalset phrase for commands


def session_plan(n_wake: int = 24, n_other: int = 12, n_commands: int = 12, seed: int | None = None,
                 room: bool = False) -> list[Prompt]:
    """A mixed, shuffled list of prompts. About 10 minutes for the defaults. room=True: every take
    is from where you'd really call out in your room (several spots), for far-field training."""
    from .evalset import CASES

    rng = random.Random(seed)
    styles = ["room", "room", "room-sofa"] if room else list(STYLES)
    prompts: list[Prompt] = []
    weights = {"hey Jarvis": 4, "Jarvis": 4, "okay Jarvis": 2, "yo Jarvis": 1}
    pool = [p for p, w in weights.items() for _ in range(w)]
    for i in range(n_wake):
        prompts.append(Prompt("wake", pool[i % len(pool)], styles[i % len(styles)]))
    for text in rng.sample(OTHER_TEXTS, min(n_other, len(OTHER_TEXTS))):
        prompts.append(Prompt("other", text, rng.choice(styles[:1]) if room
                              else rng.choice(["normal", "normal", "fast", "loud"])))
    cases = rng.sample(CASES, min(n_commands, len(CASES)))
    for i, c in enumerate(cases):
        wake = ["hey Jarvis", "Jarvis", "okay Jarvis"][i % 3]
        prompts.append(Prompt("commands", f"{wake}, {c.text}",
                              styles[0] if room else rng.choice(["normal", "fast", "normal"]), c.text))
    rng.shuffle(prompts)
    return prompts


def record_session(prompts: Iterable[Prompt], mic_name: str | None, root: Path | None = None,
                   ask: Callable[[str], str] = input, out: Callable[[str], None] = print) -> int:
    """Interactive. Enter records a take, r redoes the last, s skips, q quits."""
    from .audio import FRAME_S, Endpointer, MicStream, SpeechDetector, record_command

    root = root or CLIPS_DIR
    vad = SpeechDetector(0.5)
    saved = 0
    prompts = list(prompts)
    out(f"{len(prompts)} prompts. For each: press Enter, wait a beat, say it, then stay quiet.")
    out("Keys: Enter = record, s = skip, q = quit. Clips are saved in clips/ (never uploaded).\n")
    with MicStream(mic_name) as mic:
        i = 0
        while i < len(prompts):
            p = prompts[i]
            how = STYLES.get(p.style, p.style)
            key = ask(f"[{i + 1}/{len(prompts)}] Say \"{p.text}\"  ({how})  ").strip().lower()
            if key == "q":
                break
            if key == "s":
                i += 1
                continue
            mic.clear()
            rec = record_command(mic, vad, Endpointer(FRAME_S, 4.0, 0.8, 8.0))
            if not rec.status.value == "done":
                out(f"  Didn't hear that clearly ({rec.status.value}). Again.")
                continue
            # Keep a little silence on both sides: the wake word models need context.
            audio = np.concatenate([np.zeros(SAMPLE_RATE // 2, np.int16), rec.audio,
                                    np.zeros(SAMPLE_RATE // 2, np.int16)])
            peak = int(np.abs(rec.audio).max())
            if peak >= 32000:
                out("  That clipped (too loud). Again, a little further away.")
                continue
            name = next_name(root, p.kind)
            write_wav(root / name, audio)
            extra = {"case": p.case} if p.case else {}
            add_to_manifest(Clip(name, p.kind, p.text, p.style, extra), root)
            saved += 1
            out(f"  saved {name} ({rec.seconds:.1f}s, peak {20 * np.log10(max(peak, 1) / 32768):.0f} dBFS)")
            i += 1
    out(f"\nSaved {saved} clips in {root}.")
    return saved


AMBIENT_PROMPTS = (
    "Read aloud: any article or book page, a few sentences.",
    "Narrate what you're doing: 'okay, let me check my inventory, I need more iron'.",
    "Game talk: 'push mid, I'm low, wait for the cooldown, nice shot, who has ult?'",
    "Mutter and react: 'hm', 'oh come on', 'yeah, no, that's fine'. Cough, type, shift your chair.",
    "A pretend call: 'Hey, yeah, I'm on in ten, did you get the update?'",
    "Describe your room, your desk, or what you had for dinner.",
    "Read aloud: a few lines from a website or message thread.",
    "Complain about a game, a boss fight or lag, as if a friend were listening.",
)


def record_ambient(mic, seconds: float, root: Path | None = None, chunk_s: float = 10.0,
                   out: Callable[[str], None] = print) -> int:
    """Record the mic for `seconds` as it is, in chunks of about 10 s saved as 'other' clips (text
    'ambient'). Talk normally, read aloud, play, but never say the wake word: this is what Jarvis must
    NOT wake on. Returns the number of clips saved."""
    from .audio import FRAME_SAMPLES

    root = root or CLIPS_DIR
    frames_per_chunk = int(chunk_s * SAMPLE_RATE / FRAME_SAMPLES)
    total_frames = int(seconds * SAMPLE_RATE / FRAME_SAMPLES)
    saved = 0
    frames: list[np.ndarray] = []
    for i in range(total_frames):
        if not frames:
            out(f"Now: {AMBIENT_PROMPTS[saved % len(AMBIENT_PROMPTS)]} (never say Jarvis)")
        frames.append(mic.read())
        if len(frames) == frames_per_chunk or i == total_frames - 1:
            name = next_name(root, "other")
            write_wav(root / name, np.concatenate(frames))
            add_to_manifest(Clip(name, "other", "ambient", "ambient"), root)
            saved += 1
            frames = []
            out(f"  {saved}: {(i + 1) * FRAME_SAMPLES / SAMPLE_RATE:.0f} of {seconds:.0f} s")
    return saved
