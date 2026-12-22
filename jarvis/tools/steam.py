"""Steam: find installed games and launch them by app ID.

Reads Steam's own files (libraryfolders.vdf and appmanifest_*.acf), so it needs
no API key and only ever launches games that are actually installed.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..fuzzy import best_match
from .base import Result, ToolError

log = logging.getLogger(__name__)

# Installed "apps" that aren't games.
_NOT_GAMES = re.compile(
    r"redistributable|steam linux runtime|proton|steamworks|dedicated server|sdk\b|soundtrack",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# VDF (Valve's KeyValues text format)
# ---------------------------------------------------------------------------

_TOKEN = re.compile(r'\s*(?://[^\n]*\n?|"((?:\\.|[^"\\])*)"|(\{)|(\})|([^\s{}"]+))')
_ESCAPES = {"n": "\n", "t": "\t", "\\": "\\", '"': '"'}


def parse_vdf(text: str) -> dict:
    """Parse VDF text into nested dicts. Keys are kept as written."""
    pos = 0
    stack: list[dict] = [{}]
    key: str | None = None
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            if text[pos:].strip():
                raise ValueError(f"Bad VDF near position {pos}")
            break
        pos = m.end()
        quoted, open_, close, bare = m.groups()
        if open_:
            if key is None:
                raise ValueError("VDF block without a name")
            child: dict = {}
            stack[-1][key] = child
            stack.append(child)
            key = None
        elif close:
            if len(stack) == 1:
                raise ValueError("Unbalanced } in VDF")
            stack.pop()
        elif quoted is not None or bare is not None:
            word = bare if bare is not None else re.sub(r"\\(.)", lambda e: _ESCAPES.get(e[1], e[1]), quoted)
            if key is None:
                key = word
            else:
                stack[-1][key] = word
                key = None
    return stack[0]


def _get(d: dict, name: str):
    """Case-insensitive key lookup (Valve isn't consistent)."""
    for k, v in d.items():
        if k.lower() == name.lower():
            return v
    return None


# ---------------------------------------------------------------------------
# Library
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Game:
    app_id: str
    name: str
    last_played: int = 0  # Unix time, from the manifest when Steam records it
    install_dir: str = ""  # folder name under steamapps/common


def find_steam_dir(override: str | None = None) -> Path:
    if override:
        return Path(os.path.expandvars(override))
    if sys.platform == "win32":
        import winreg

        for hive, key, value in (
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
        ):
            try:
                with winreg.OpenKey(hive, key) as k:
                    return Path(winreg.QueryValueEx(k, value)[0])
            except OSError:
                continue
        return Path(r"C:\Program Files (x86)\Steam")
    return Path.home() / ".steam" / "steam"


def running_app_id() -> int:
    """Steam's own note of the running game; 0 when none or not on Windows."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            return int(winreg.QueryValueEx(k, "RunningAppID")[0])
    except (ImportError, OSError, ValueError):
        return 0


def library_dirs(steam_dir: Path) -> list[Path]:
    dirs = [steam_dir]
    vdf = steam_dir / "steamapps" / "libraryfolders.vdf"
    if vdf.exists():
        root = _get(parse_vdf(vdf.read_text(encoding="utf-8", errors="replace")), "libraryfolders") or {}
        for entry in root.values():
            # New format: "0" { "path" "D:\\SteamLibrary" ... }. Old format: "1" "D:\\SteamLibrary".
            path = _get(entry, "path") if isinstance(entry, dict) else entry
            if isinstance(path, str):  # non-path keys are filtered by the exists() check
                p = Path(path)
                if p not in dirs and (p / "steamapps").exists():
                    dirs.append(p)
    return dirs


def installed_games(steam_dir: Path) -> list[Game]:
    games: dict[str, Game] = {}
    for lib in library_dirs(steam_dir):
        for acf in sorted((lib / "steamapps").glob("appmanifest_*.acf")):
            try:
                state = _get(parse_vdf(acf.read_text(encoding="utf-8", errors="replace")), "AppState") or {}
            except (OSError, ValueError) as e:
                log.warning("Skipping %s: %s", acf.name, e)
                continue
            app_id, name = _get(state, "appid"), _get(state, "name")
            if app_id and name and not _NOT_GAMES.search(name):
                try:
                    last = int(_get(state, "LastPlayed") or 0)
                except ValueError:
                    last = 0
                games[app_id] = Game(app_id, name, last, str(_get(state, "installdir") or ""))
    return sorted(games.values(), key=lambda g: g.name.lower())


def default_opener(uri: str) -> None:
    if sys.platform == "win32":
        os.startfile(uri)
    else:
        import webbrowser

        webbrowser.open(uri)


class Steam:
    def __init__(
        self,
        steam_dir: Path | str | None = None,
        aliases: dict[str, str] | None = None,
        opener: Callable[[str], None] = default_opener,
    ):
        self.steam_dir = find_steam_dir(str(steam_dir) if steam_dir else None)
        self.aliases = {k.lower(): v for k, v in (aliases or {}).items()}
        self._open = opener
        self._games: list[Game] | None = None

    def games(self, refresh: bool = False) -> list[Game]:
        if self._games is None or refresh:
            self._games = installed_games(self.steam_dir)
            log.info("Found %d installed Steam games in %s", len(self._games), self.steam_dir)
        return self._games

    def vocabulary(self, limit: int = 30) -> list[str]:
        """Game names for Whisper's prompt, most recently played first, symbols removed."""
        recent = sorted(self.games(), key=lambda g: g.last_played, reverse=True)[:limit]
        names = [re.sub(r"[™®©]", "", g.name).strip() for g in recent]
        return names + [a for a in self.aliases if a.isalpha() and len(a) > 3]

    def find(self, name: str) -> Game:
        games = self.games()
        if not games:
            raise ToolError(f"I can't find any installed Steam games in {self.steam_dir}.")
        wanted = self.aliases.get(name.strip().lower(), name)
        by_name = {g.name: g for g in games}
        match = best_match(wanted, by_name)
        if match is None:
            # A game installed since start-up? Look once more before giving up.
            by_name = {g.name: g for g in self.games(refresh=True)}
            match = best_match(wanted, by_name)
        if match is None:
            raise ToolError(f"I couldn't find {name} in your Steam library.")
        return by_name[match[0]]

    def running(self) -> Game | None:
        """The game Steam says is running (HKCU RunningAppID), if it's in the library."""
        app_id = running_app_id()
        if not app_id:
            return None
        for g in self.games():
            if str(g.app_id) == str(app_id):
                return g
        return None

    def downloads(self) -> Result:
        """Games still downloading or updating, with how far along each is."""
        busy = [f"{n} {p}%" if p is not None else f"{n} waiting" for n, p in self.download_progress()]
        if not busy:
            return Result.done("Nothing is downloading.", news=True)
        return Result.done("Downloading " + ", ".join(busy[:3]) + ".", news=True)

    def download_progress(self) -> list[tuple[str, int | None]]:
        """(game, percent or None when it hasn't started) for every download or update in progress."""
        busy: list[tuple[str, int | None]] = []
        for lib in library_dirs(self.steam_dir):
            for acf in sorted((lib / "steamapps").glob("appmanifest_*.acf")):
                try:
                    state = _get(parse_vdf(acf.read_text(encoding="utf-8", errors="replace")), "AppState") or {}
                    name = _get(state, "name")
                    flags = int(_get(state, "StateFlags") or 0)
                    total = int(_get(state, "BytesToDownload") or 0)
                    done = int(_get(state, "BytesDownloaded") or 0)
                except (OSError, ValueError):
                    continue
                if name and not _NOT_GAMES.search(name) and (flags & (1 | 2 | 256 | 1024) and flags & 4 == 0 or 0 < done < total):
                    busy.append((name, min(done, total) * 100 // total if total else None))
        return busy

    def playtime_minutes(self, key: str = "Playtime") -> dict[str, int]:
        """Minutes played per app id, from Steam's local settings (most played account wins).
        key "Playtime" is all time; "Playtime2wks" is Steam's own last-two-weeks figure."""
        best: dict[str, int] = {}
        for cfg in sorted((self.steam_dir / "userdata").glob("*/config/localconfig.vdf")):
            try:
                root = parse_vdf(cfg.read_text(encoding="utf-8", errors="replace"))
            except (OSError, ValueError):
                continue
            apps = root
            for part in ("UserLocalConfigStore", "Software", "Valve", "Steam", "apps"):
                apps = _get(apps, part) or {}
            for app_id, info in apps.items():
                try:
                    minutes = int(_get(info, key) or 0) if isinstance(info, dict) else 0
                except ValueError:
                    continue
                best[app_id] = max(best.get(app_id, 0), minutes)
        return best

    def playtime(self, name: str = "") -> Result:
        """How long a game has been played; with no name, the most played games."""
        times = self.playtime_minutes()
        if not times:
            raise ToolError("I can't find your Steam play times.")

        def hours(m: int) -> str:
            return f"{m / 60:.0f} hours" if m >= 120 else f"{m} minutes"

        if name.strip():
            game = self.find(name)
            m = times.get(str(game.app_id), 0)
            if not m:
                return Result.done(f"You haven't played {game.name} yet.", news=True)
            return Result.done(f"You've played {game.name} for {hours(m)}.", news=True)
        by_id = {str(g.app_id): g.name for g in self.games()}
        top = sorted(((m, by_id[a]) for a, m in times.items() if a in by_id and m), reverse=True)[:3]
        if not top:
            raise ToolError("I can't find your Steam play times.")
        return Result.done("Most played: " + ", ".join(f"{n}, {hours(m)}" for m, n in top) + ".", news=True)

    def launch(self, name: str) -> Result:
        game = self.find(name)
        self._open(f"steam://rungameid/{game.app_id}")
        return Result.done(f"Launching {game.name}", app_id=game.app_id, game=game.name)
