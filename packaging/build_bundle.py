"""Stage the files that go into the Jarvis installer, and refuse anything personal.

    uv run python packaging/build_bundle.py --out dist/Jarvis --tile <jarvis-tile.exe> --uv <uv.exe>

What goes in is an allowlist, never "the project folder":
- the `jarvis` package, only files git tracks (so clips, state, logs, models, your voice check
  and your personal wake detector can't come along: they are never tracked),
- pyproject.toml, uv.lock and .python-version (uv installs the exact same packages),
- a fresh config.toml made from packaging/config.template.toml (not your config.toml),
- the friend README, third-party notices, the install/uninstall scripts,
- the built tile and uv.exe, if given.

Then every staged file is checked (see `privacy_problems`): no recordings, models or logs by
name or type, and no personal words inside text files. The words come from
packaging/privacy-terms.txt, packaging/privacy-terms.local.txt (git-ignored: put anything you
don't want in the public repo there) and values taken from your own config.toml (microphone
name, app paths, playlist IDs). Any hit stops the build.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent

# Copied as they are (path in the repo -> path in the bundle).
TOP_FILES = {
    "pyproject.toml": "pyproject.toml",
    "uv.lock": "uv.lock",
    ".python-version": ".python-version",
    "tile/src-tauri/icons/icon.ico": "jarvis.ico",
}
# Made from packaging/ (source in packaging/ -> path in the bundle).
PACKAGING_FILES = {
    "config.template.toml": "config.toml",
    "README.friend.md": "README.md",
    "THIRD_PARTY.md": "THIRD-PARTY-NOTICES.md",
    "install.ps1": "install.ps1",
    "uninstall.ps1": "uninstall.ps1",
}
# Also keep a pristine copy so "reset to defaults" has something to go back to.
DEFAULT_CONFIG_COPY = "config.default.toml"
TILE_IN_BUNDLE = "tile/jarvis-tile.exe"
UV_IN_BUNDLE = "bin/uv.exe"

# Binary files allowed in the bundle, by exact path. Everything else must be text.
ALLOWED_BINARIES = {
    "jarvis/wake_data/jarvis_bare_v1.npz",  # trained on synthetic voices only (docs/wake-word.md)
    "jarvis.ico",
    TILE_IN_BUNDLE,
    UV_IN_BUNDLE,
}
TEXT_SUFFIXES = {".py", ".toml", ".lock", ".md", ".txt", ".html", ".ps1", ".json", ".css", ".js", ""}
# Never allowed, whatever the allowlist says.
BANNED_DIRS = {"clips", "state", "logs", "models", "voice-samples", ".git", ".venv", "__pycache__", "tests"}
BANNED_SUFFIXES = {".wav", ".mp3", ".flac", ".ogg", ".onnx", ".tflite", ".bin", ".jsonl", ".token", ".bak",
                   ".pyc", ".lnk", ".log", ".db", ".sqlite"}
BANNED_NAMES = {"personal.npz", "verifier.npz", ".env", "duck.json", "voice.json", "memory.json",
                "reminders.json", "tile-settings.json"}


@dataclass
class Problem:
    path: str
    why: str

    def __str__(self) -> str:
        return f"{self.path}: {self.why}"


# ---------------------------------------------------------------------------
# Personal words

def _terms_from_file(path: Path) -> list[str]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


_DRIVE_PATH = re.compile(r"""^"?([A-Za-z]:\\[^"]+?\.(?:exe|lnk))""", re.IGNORECASE)


def terms_from_config(config_path: Path) -> list[str]:
    """Values from your own config.toml that would identify you or your PC: the microphone name,
    full program paths outside the usual Windows variables, playlist IDs."""
    if not config_path.exists():
        return []
    raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    terms: list[str] = []
    mic = str(raw.get("audio", {}).get("input_device") or "").strip()
    if len(mic) >= 4:
        terms.append(mic)
    for value in raw.get("apps", {}).values():
        command = value.get("open", "") if isinstance(value, dict) else str(value)
        m = _DRIVE_PATH.match(command.strip())
        if m:
            terms.append(m.group(1))
    for value in raw.get("spotify", {}).get("playlists", {}).values():
        ident = str(value).rstrip("/").split("/")[-1].split("?")[0]
        if len(ident) >= 16:
            terms.append(ident)
    return terms


def personal_terms(config_path: Path = ROOT / "config.toml") -> list[str]:
    terms = _terms_from_file(HERE / "privacy-terms.txt") + _terms_from_file(HERE / "privacy-terms.local.txt")
    terms += terms_from_config(config_path)
    return sorted({t for t in terms if len(t) >= 3}, key=str.lower)


# ---------------------------------------------------------------------------
# The check

def _parts(rel: str) -> list[str]:
    return rel.replace("\\", "/").split("/")


def privacy_problems(bundle: Path, terms: Iterable[str]) -> list[Problem]:
    """Everything in `bundle` that must not be shared. Empty list = fine."""
    problems: list[Problem] = []
    patterns = [(t, re.compile(re.escape(t), re.IGNORECASE)) for t in terms]
    for path in sorted(p for p in bundle.rglob("*") if p.is_file()):
        rel = path.relative_to(bundle).as_posix()
        parts = _parts(rel)
        if BANNED_DIRS & set(parts[:-1]):
            problems.append(Problem(rel, "inside a folder that holds personal data or build leftovers"))
            continue
        if path.name.lower() in BANNED_NAMES or path.suffix.lower() in BANNED_SUFFIXES:
            problems.append(Problem(rel, "a recording, model, log, state or backup file"))
            continue
        if rel in ALLOWED_BINARIES:
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES:
            problems.append(Problem(rel, "not on the list of files the installer may carry"))
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            problems.append(Problem(rel, "binary content in a text file"))
            continue
        for term, pat in patterns:
            if pat.search(text):
                problems.append(Problem(rel, f"contains a personal word ({_hint(term)})"))
    return problems


def _hint(term: str) -> str:
    """Name the term without printing all of it (it may be private)."""
    return term[:2] + "*" * max(1, len(term) - 2)


# ---------------------------------------------------------------------------
# Staging

def git_tracked(prefix: str, root: Path = ROOT) -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z", "--", prefix], cwd=root, capture_output=True, check=True)
    return [p for p in out.stdout.decode("utf-8").split("\0") if p]


def git_dirty(paths: list[str], root: Path = ROOT) -> list[str]:
    out = subprocess.run(["git", "status", "--porcelain", "--", *paths], cwd=root, capture_output=True,
                         text=True, check=True)
    return [line[3:] for line in out.stdout.splitlines() if line.strip()]


def git_version(root: Path = ROOT) -> str:
    try:
        out = subprocess.run(["git", "describe", "--tags", "--always", "--dirty"], cwd=root, capture_output=True,
                             text=True, check=True)
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def stage(out: Path, tile: Path | None = None, uv: Path | None = None, root: Path = ROOT,
          version: str | None = None) -> list[str]:
    """Copy the allowlist into `out` (emptied first). Returns the bundle's files."""
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    files: list[tuple[Path, str]] = [(root / rel, rel) for rel in git_tracked("jarvis", root)]
    files += [(root / src, dst) for src, dst in TOP_FILES.items()]
    files += [(HERE / src, dst) for src, dst in PACKAGING_FILES.items()]
    files.append((HERE / "config.template.toml", DEFAULT_CONFIG_COPY))
    if tile is not None:
        files.append((tile, TILE_IN_BUNDLE))
    if uv is not None:
        files.append((uv, UV_IN_BUNDLE))
    for src, dst in files:
        if not src.is_file():
            raise FileNotFoundError(f"missing {src}")
        target = out / dst
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target)
    info = {"version": version or git_version(root), "built": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%MZ")}
    (out / "version.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    return sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / "Jarvis")
    ap.add_argument("--tile", type=Path, help="the built jarvis-tile.exe")
    ap.add_argument("--uv", type=Path, help="uv.exe to ship (the installer uses it to set up Python)")
    ap.add_argument("--version", help="version label (default: git describe)")
    ap.add_argument("--allow-dirty", action="store_true", help="build even with uncommitted changes in jarvis/")
    ap.add_argument("--check-only", type=Path, help="only run the privacy check on an existing folder")
    args = ap.parse_args(argv)

    terms = personal_terms()
    if args.check_only:
        problems = privacy_problems(args.check_only, terms)
    else:
        dirty = git_dirty(["jarvis", *TOP_FILES])
        if dirty and not args.allow_dirty:
            print("Uncommitted changes (commit them, or --allow-dirty):\n  " + "\n  ".join(dirty))
            return 2
        if args.tile is None or args.uv is None:
            print("Note: no --tile or --uv given; the bundle is for checking only, not for an installer.")
        files = stage(args.out, args.tile, args.uv, version=args.version)
        problems = privacy_problems(args.out, terms)
        print(f"Staged {len(files)} files in {args.out}")
    if problems:
        print(f"Privacy check FAILED ({len(problems)}):")
        for p in problems:
            print(f"  {p}")
        return 1
    print(f"Privacy check passed ({len(terms)} personal words checked).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
