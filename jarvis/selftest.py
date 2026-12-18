"""`jarvis selftest`: is everything Jarvis needs in place on this PC?

Each check says PASS, WARN (works, but something is missing or odd) or FAIL
(a feature won't work), with what to do about it. Nothing here changes
anything, opens apps or plays sound. `--online` also makes one small Claude
request (a fraction of a cent) and asks Spotify what's playing.

`--json` prints machine-readable results, for running it remotely.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from .config import DEFAULT_CONFIG_PATH, LOG_DIR, Config, load_config

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"


@dataclass
class Check:
    name: str
    status: str
    detail: str
    fix: str = ""


CheckFn = Callable[[Config], Check]


def check_mic(cfg: Config, seconds: float = 1.5) -> Check:
    from .audio import FRAME_SAMPLES, MicStream

    name = "Microphone"
    try:
        with MicStream(cfg.audio.input_device) as mic:
            frames = [mic.read(timeout=3.0) for _ in range(int(seconds * 16000 / FRAME_SAMPLES))]
            where = f"{mic.device.name} ({mic.device.hostapi})" if mic.device else "system default"
    except LookupError as e:
        return Check(name, FAIL, str(e), "Fix [audio] input_device in config.toml (see `jarvis devices`).")
    except queue.Empty:
        return Check(name, FAIL, "The mic opened but sent no audio for 3 seconds.",
                     "Check it isn't disabled in Windows Sound settings, or replug it.")
    except Exception as e:
        return Check(name, FAIL, f"Couldn't open the mic: {e}", "Is it plugged in, and free (not exclusive to another app)?")
    audio = np.concatenate(frames).astype(np.float64)
    rms = float(np.sqrt(np.mean(audio**2)))
    dbfs = 20 * np.log10(max(rms, 1e-9) / 32768)
    if rms < 1:
        return Check(name, FAIL, f"{where}: only digital silence.", "The mic is muted in Windows or on the device.")
    return Check(name, PASS, f"{where}: room level {dbfs:.0f} dBFS.")


def check_wake(cfg: Config) -> Check:
    from .wake import VERIFIER_PATH, from_config

    t = time.perf_counter()
    wake = from_config(cfg.wake)
    parts = [f"{cfg.wake.model} (threshold {cfg.wake.threshold})"]
    if wake.bare_head is not None:
        parts.append(f"bare 'Jarvis' (threshold {cfg.wake.bare_threshold})")
    detail = f"{' + '.join(parts)} loaded in {time.perf_counter() - t:.1f}s."
    if cfg.wake.verifier and wake.verifier is None:
        return Check("Wake word", WARN, detail + " No personal voice check yet.",
                     "Record clips and run `uv run jarvis wake train` so only your voice wakes Jarvis.")
    if wake.verifier is not None:
        detail += f" Voice check from {VERIFIER_PATH.name} (threshold {cfg.wake.verifier_threshold})."
    return Check("Wake word", PASS, detail)


def check_vad(cfg: Config) -> Check:
    from .audio import SpeechDetector

    SpeechDetector(cfg.record.vad_threshold)
    return Check("Speech detector", PASS, "Silero VAD loaded.")


def check_whisper(cfg: Config) -> Check:
    from .stt import load_transcriber, parakeet_ready

    t = time.perf_counter()
    stt = load_transcriber(cfg.stt)
    load_s = time.perf_counter() - t
    _, s = stt.transcribe(np.zeros(16000, dtype=np.int16))
    status = PASS if s < 1.0 else WARN
    fix = "" if status == PASS else "Slow: use the Parakeet recognizer ([stt] engine = \"parakeet\")."
    if cfg.stt.engine == "parakeet" and not parakeet_ready():
        status, fix = WARN, "The fast recognizer isn't downloaded: uv run jarvis stt download"
    return Check("Speech recognition", status, f"{stt.label} loaded in {load_s:.1f}s; 1 s of audio took {s:.2f}s.", fix)


def check_voice(cfg: Config) -> Check:
    from .speech import Speaker
    from .tts import CLOUD_ENGINES

    sp = Speaker(cfg.replies)
    main = sp.state.choice
    problem = sp.engine(main).problem()
    fb = sp._fallback_choice()
    fb_problem = sp.engine(fb).problem() if fb else "none set"
    if problem and (fb_problem is not None):
        return Check("Voice", WARN, f"{main.label} can't speak ({problem}) and there's no working fallback; replies are chimes only.",
                     "Run `uv run jarvis voice download` (Piper) or `uv run jarvis voice download kokoro`.")
    if problem:
        return Check("Voice", WARN, f"{main.label} can't speak ({problem}); using {fb.label if fb else 'chimes'} instead.",
                     "Fix that, or `uv run jarvis voice set piper`.")
    audio, _ = sp.synthesize("Test.")
    note = ""
    if main.engine in CLOUD_ENGINES and fb_problem:
        return Check("Voice", WARN, f"{main.label} ready, but the offline fallback ({fb_problem}) isn't, so with no internet replies are chimes.",
                     "Run `uv run jarvis voice download`.")
    if main.engine in CLOUD_ENGINES:
        note = f" Offline fallback: {fb.label if fb else 'none'}."
    return Check("Voice", PASS if len(audio) else FAIL, f"{main.label} ready.{note}")


def check_keys(cfg: Config) -> Check:
    from . import creds

    missing = [label for name, label in creds.KEYS.items() if not creds.is_set(name)]
    if missing:
        return Check("Keys", FAIL, "Missing: " + "; ".join(missing), "Run `uv run jarvis keys`.")
    if os.environ.get("ANTHROPIC_API_KEY"):
        return Check("Keys", WARN, "ANTHROPIC_API_KEY is set as an environment variable.",
                     "Remove it: keys belong in Credential Manager only.")
    return Check("Keys", PASS, "Claude and Spotify keys are in Credential Manager.")


def check_spotify(cfg: Config, online: bool = False) -> Check:
    from .tools import Toolbox

    sp = Toolbox(cfg).spotify
    if not sp.is_connected():
        return Check("Spotify", FAIL, "Not signed in.", "Run `uv run jarvis tool spotify login`.")
    if not online:
        return Check("Spotify", PASS, "Signed in (not contacted; use --online).")
    r = sp.now_playing()
    return Check("Spotify", PASS if r.ok else WARN, f"Signed in; now playing: {r.message}")


def check_claude(cfg: Config, online: bool = False) -> Check:
    if not online:
        return Check("Claude", PASS, "Not contacted (use --online).")
    from .commands import default_brain
    from .tools import Toolbox

    t = time.perf_counter()
    d = default_brain(Toolbox(cfg)).decide("what's playing")
    s = time.perf_counter() - t
    names = [c.name for c in d.calls]
    ok = names == ["now_playing"]
    return Check("Claude", PASS if ok else WARN, f"Answered in {s:.1f}s with {names or d.reply!r}.")


def check_steam(cfg: Config) -> Check:
    from .tools import Toolbox

    try:
        games = Toolbox(cfg).steam.games()
    except Exception as e:
        return Check("Steam", FAIL, f"Can't read the library: {e}", "Set [steam] path in config.toml.")
    if not games:
        return Check("Steam", WARN, "Library found but no games installed.")
    return Check("Steam", PASS, f"{len(games)} games installed.")


def check_voicemeeter(cfg: Config) -> Check:
    from .tools.voicemeeter import voicemeeter_running

    if not voicemeeter_running():
        return Check("Voicemeeter", WARN, "Not running; volume, mute and output commands won't work.",
                     "Start Voicemeeter Banana.")
    from .tools import Toolbox

    status = Toolbox(cfg).voicemeeter.status()
    parts = [f"{k} {v['gain_db']:+.0f} dB{' muted' if v['muted'] else ''}" for k, v in status.items()]
    return Check("Voicemeeter", PASS, ", ".join(parts))


def check_apps(cfg: Config) -> Check:
    from .tools.apps import parse_apps, split_command

    missing = []
    apps = parse_apps(cfg.apps)
    for app in apps.values():
        if "://" in app.command or app.command.endswith(":"):
            continue  # a URI, opened by Windows
        exe = split_command(app.command)[0]
        if not (Path(exe).exists() or shutil.which(exe)):
            missing.append(app.name)
    if missing:
        return Check("Apps", WARN, f"Can't find the program for: {', '.join(missing)}.",
                     "Fix their command in [apps] in config.toml.")
    return Check("Apps", PASS, f"{len(apps)} apps, all programs found.")


def is_jarvis_loop(cmdline: list[str]) -> bool:
    """`python -m jarvis run`, `jarvis.exe listen`, `uv run jarvis listen`, ..."""
    args = [a.lower() for a in cmdline]
    for i, a in enumerate(args):
        if a in ("jarvis", "jarvis.exe") or a.endswith(("\\jarvis.exe", "/jarvis", "\\jarvis")):
            return any(x in ("run", "listen") for x in args[i + 1:])
    return False


def check_one_copy(cfg: Config) -> Check:
    import psutil

    me = os.getpid()
    parent = psutil.Process(me).parent()
    skip = {me, parent.pid if parent else -1}
    others = []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        if p.info["pid"] in skip or "python" not in (p.info["name"] or "").lower():
            continue
        if is_jarvis_loop([str(a) for a in p.info["cmdline"] or []]):
            others.append(str(p.info["pid"]))
    if others:
        return Check("One copy", WARN, f"Jarvis is already running (process {', '.join(others)}).",
                     "Fine for the tray app; quit it before `jarvis listen`, or both answer.")
    return Check("One copy", PASS, "No other Jarvis listening.")


def check_startup(cfg: Config) -> Check:
    from .startup import shortcut_path

    if shortcut_path().exists():
        return Check("Start at logon", PASS, "Startup shortcut installed.")
    return Check("Start at logon", WARN, "Not installed.", "Run `uv run jarvis startup install` from your own terminal.")


def check_logs(cfg: Config) -> Check:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    probe = LOG_DIR / ".selftest"
    probe.write_text("ok", encoding="utf-8")
    probe.unlink()
    return Check("Logs", PASS, f"{LOG_DIR} is writable.")


def default_checks(online: bool = False, mic: bool = True) -> list[tuple[str, CheckFn]]:
    checks: list[tuple[str, CheckFn]] = [
        ("Logs", check_logs),
        ("One copy", check_one_copy),
        ("Keys", check_keys),
    ]
    if mic:
        checks.append(("Microphone", check_mic))
    checks += [
        ("Wake word", check_wake),
        ("Speech detector", check_vad),
        ("Speech recognition", check_whisper),
        ("Voice", check_voice),
        ("Claude", lambda c: check_claude(c, online)),
        ("Spotify", lambda c: check_spotify(c, online)),
        ("Steam", check_steam),
        ("Voicemeeter", check_voicemeeter),
        ("Apps", check_apps),
        ("Start at logon", check_startup),
    ]
    return checks


def run_checks(cfg: Config | None, checks: list[tuple[str, CheckFn]],
               on_result: Callable[[Check], None] = lambda c: None) -> list[Check]:
    results = []
    for name, fn in checks:
        if cfg is None:
            result = Check(name, FAIL, "Skipped: config.toml didn't load.")
        else:
            try:
                result = fn(cfg)
            except Exception as e:  # one broken check must not hide the others
                result = Check(name, FAIL, f"{type(e).__name__}: {e}")
        results.append(result)
        on_result(result)
    return results


def format_check(c: Check) -> str:
    line = f"[{c.status}] {c.name}: {c.detail}"
    return line + (f"\n       -> {c.fix}" if c.fix else "")


def main(config_path: str | Path = DEFAULT_CONFIG_PATH, online: bool = False, as_json: bool = False,
         mic: bool = True) -> int:
    results: list[Check] = []
    cfg: Config | None
    try:
        cfg = load_config(config_path)
        results.append(Check("Config", PASS, f"{config_path} loaded."))
    except Exception as e:
        cfg = None
        results.append(Check("Config", FAIL, str(e), "Fix config.toml; unknown or misspelled settings are errors."))
    if not as_json:
        print(format_check(results[0]))
    def show(c: Check) -> None:
        if not as_json:
            print(format_check(c))

    results += run_checks(cfg, default_checks(online, mic), on_result=show)
    fails = sum(c.status == FAIL for c in results)
    warns = sum(c.status == WARN for c in results)
    if as_json:
        print(json.dumps({"fails": fails, "warns": warns, "checks": [asdict(c) for c in results]}, indent=2))
    else:
        print(f"\n{len(results)} checks: {fails} failed, {warns} warnings.")
    return 1 if fails else 0
