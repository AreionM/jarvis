"""PC actions: lock, sleep, shutdown, restart, switch window, quit the running game, temperatures.

Shutdown, restart and quitting a game ask for a spoken yes first (like closing an app).
Temperatures come from LibreHardwareMonitor's web server (Options > Remote Web Server),
because an AMD GPU's sensors aren't readable by Windows itself. HWiNFO's shared memory
(Sensors > Shared Memory Support) works too when no web server answers.
"""

from __future__ import annotations

import logging
import re
import struct
import subprocess
import sys
from collections.abc import Callable
from typing import Any

import httpx

from .base import Result, ToolError

log = logging.getLogger(__name__)

ACTIONS = ("lock", "sleep", "shutdown", "restart", "switch_window", "quit_game", "gpu_temp", "cpu_temp")
CONFIRMED = {"shutdown": "Shut down the PC?", "restart": "Restart the PC?"}
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
VK_MENU, VK_TAB, KEYUP = 0x12, 0x09, 0x2


def _run(args: list[str]) -> None:
    subprocess.run(args, check=False, capture_output=True, creationflags=_NO_WINDOW)


def _alt_tab() -> None:
    import ctypes

    u = ctypes.windll.user32
    u.keybd_event(VK_MENU, 0, 0, 0)
    u.keybd_event(VK_TAB, 0, 0, 0)
    u.keybd_event(VK_TAB, 0, KEYUP, 0)
    u.keybd_event(VK_MENU, 0, KEYUP, 0)


def game_processes(install_dir: str = "") -> list[tuple[int, str]]:
    """(pid, name) of programs running from steamapps/common/<install_dir> in a Steam library."""
    import psutil

    found = []
    for p in psutil.process_iter(["pid", "name", "exe"]):
        exe = (p.info.get("exe") or "").lower().replace("/", "\\")
        if install_dir and f"\\steamapps\\common\\{install_dir.lower()}\\" in exe:
            found.append((p.info["pid"], p.info["name"]))
    return found


def _temps(node: dict[str, Any], path: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], str, float]]:
    out = []
    here = path + (str(node.get("Text", "")),)
    value = str(node.get("Value", ""))
    m = re.match(r"\s*(-?\d+(?:[.,]\d+)?)\s*°C", value)
    if m and not node.get("Children"):
        out.append((path, here[-1], float(m.group(1).replace(",", "."))))
    for child in node.get("Children") or []:
        out += _temps(child, here)
    return out


def pick_temp(tree: dict[str, Any], kind: str) -> tuple[str, float] | None:
    """The main temperature of the GPU or CPU in a LibreHardwareMonitor data.json tree."""
    hw = re.compile(r"radeon|nvidia|geforce|\bgpu\b|arc ", re.I) if kind == "gpu" else re.compile(
        r"ryzen|intel|core i|\bcpu\b|threadripper", re.I)
    prefer = ("gpu core", "gpu hot spot") if kind == "gpu" else ("core (tctl", "cpu package", "tdie", "tctl")
    cands = [(n, v) for path, n, v in _temps(tree) if any(hw.search(p) for p in path)]
    for key in prefer:
        for n, v in cands:
            if key in n.lower():
                return n, v
    return cands[0] if cands else None


HWINFO_SM = "Global\\HWiNFO_SENS_SM2"
_HDR = struct.Struct("<4sIIqIIIIII")  # signature, version, revision, poll time, then sensor/reading tables
_SENSOR_NAME = (8, 128)  # offset, length of the original sensor name in a sensor element
_READING = struct.Struct("<III128s128s16sdddd")  # type, sensor index, id, label, user label, unit, value, min, max, avg


def parse_hwinfo(buf: bytes) -> list[tuple[str, str, float]]:
    """(sensor name, reading label, °C) for every temperature in HWiNFO's shared memory."""
    sig, _v, _r, _poll, s_off, s_size, s_n, r_off, r_size, r_n = _HDR.unpack_from(buf, 0)
    if sig not in (b"HWiS", b"SiWH"):
        raise ValueError("not HWiNFO shared memory")

    def text(raw: bytes) -> str:
        return raw.split(b"\0", 1)[0].decode("utf-8", "replace")

    sensors = [text(buf[s_off + i * s_size + _SENSOR_NAME[0]: s_off + i * s_size + _SENSOR_NAME[0] + 128])
               for i in range(s_n)]
    out = []
    for i in range(r_n):
        kind, sensor, _id, label, user, unit, value, *_ = _READING.unpack_from(buf, r_off + i * r_size)
        if kind == 1 and text(unit).strip().upper().endswith("C"):
            out.append((sensors[sensor] if sensor < len(sensors) else "", text(user) or text(label), value))
    return out


def _read_hwinfo() -> bytes:
    import ctypes
    from ctypes import wintypes

    k = ctypes.windll.kernel32
    k.OpenFileMappingW.restype = wintypes.HANDLE
    k.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.MapViewOfFile.restype = ctypes.c_void_p
    k.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
    handle = k.OpenFileMappingW(0x4, False, HWINFO_SM)  # FILE_MAP_READ
    if not handle:
        raise OSError("HWiNFO shared memory is off")
    try:
        view = k.MapViewOfFile(handle, 0x4, 0, 0, 0)
        if not view:
            raise OSError("couldn't map HWiNFO memory")
        try:
            head = ctypes.string_at(view, _HDR.size)
            *_, s_off, s_size, s_n, r_off, r_size, r_n = _HDR.unpack(head)
            return ctypes.string_at(view, max(s_off + s_size * s_n, r_off + r_size * r_n))
        finally:
            k.UnmapViewOfFile(view)
    finally:
        k.CloseHandle(handle)


def pick_hwinfo(rows: list[tuple[str, str, float]], kind: str) -> tuple[str, float] | None:
    hw = re.compile(r"gpu|radeon|nvidia|geforce", re.I) if kind == "gpu" else re.compile(r"cpu|ryzen|intel|core i", re.I)
    prefer = ("gpu temperature", "gpu hot spot") if kind == "gpu" else ("cpu (tctl", "cpu package", "cpu die", "tdie")
    cands = [(lbl, v) for sensor, lbl, v in rows if hw.search(sensor) or hw.search(lbl)]
    for key in prefer:
        for lbl, v in cands:
            if key in lbl.lower():
                return lbl, v
    return cands[0] if cands else None


class Pc:
    def __init__(
        self,
        run: Callable[[list[str]], None] = _run,
        alt_tab: Callable[[], None] = _alt_tab,
        processes: Callable[[str], list[tuple[int, str]]] = game_processes,
        running_game: Callable[[], Any] = lambda: None,
        sensors_url: str = "http://localhost:8085/data.json",
        http: httpx.Client | None = None,
        hwinfo: Callable[[], bytes] = _read_hwinfo,
    ):
        self._hwinfo = hwinfo
        self._run, self._alt_tab, self._processes = run, alt_tab, processes
        self._running_game = running_game
        self.sensors_url = sensors_url
        self.http = http or httpx.Client(timeout=2.0)

    def __call__(self, action: str, confirmed: bool = False) -> Result:
        if action not in ACTIONS:
            raise ToolError(f"Unknown PC action {action!r}.")
        if sys.platform != "win32" and action in ("lock", "sleep", "shutdown", "restart", "switch_window"):
            raise ToolError("That only works on Windows.")
        if action in ("gpu_temp", "cpu_temp"):
            return self._temp(action[:3])
        if action == "quit_game":
            return self._quit_game(confirmed)
        if action in CONFIRMED and not confirmed:
            return Result(True, CONFIRMED[action], news=True, needs_confirmation=True)
        if action == "lock":
            self._run(["rundll32.exe", "user32.dll,LockWorkStation"])
            return Result.done("Locking.")
        if action == "sleep":
            self._run(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
            return Result.done("Going to sleep.")
        if action == "shutdown":
            self._run(["shutdown", "/s", "/t", "5"])
            return Result.done("Shutting down.", news=True)
        if action == "restart":
            self._run(["shutdown", "/r", "/t", "5"])
            return Result.done("Restarting.", news=True)
        self._alt_tab()
        return Result.done("OK.")

    def _quit_game(self, confirmed: bool) -> Result:
        game = self._running_game()
        if not game:
            return Result.done("No game is running.", news=True)
        procs = self._processes(getattr(game, "install_dir", ""))
        name = game.name
        if not confirmed:
            return Result(True, f"Quit {name}?", news=True, needs_confirmation=True)
        if not procs:
            raise ToolError(f"I couldn't find {name}'s program to close.")
        for pid, _ in procs:  # no /F: the game is asked to close like clicking X
            self._run(["taskkill", "/PID", str(pid)])
        return Result.done(f"Asking {name} to close.", news=True)

    def _temp(self, kind: str) -> Result:
        label = kind.upper()
        picked = None
        try:
            picked = pick_temp(self.http.get(self.sensors_url).json(), kind)
        except (httpx.HTTPError, ValueError):
            pass
        if picked is None:
            try:  # no web server: HWiNFO's shared memory (Sensors > Shared Memory Support)
                picked = pick_hwinfo(parse_hwinfo(self._hwinfo()), kind)
            except (OSError, ValueError, struct.error, AttributeError):
                raise ToolError(
                    f"I can't read the {label} temperature. Turn on Shared Memory Support in HWiNFO's "
                    "sensor settings, or run LibreHardwareMonitor with its web server on."
                ) from None
        if not picked:
            raise ToolError(f"I found no {label} temperature sensor.")
        return Result.done(f"The {label} is at {picked[1]:.0f} degrees.", news=True, temp_c=picked[1])
