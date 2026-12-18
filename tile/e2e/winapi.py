"""Small Windows helpers for the tile harness (ctypes only): windows, monitors, mouse, keys, screen capture."""
from __future__ import annotations

import ctypes
import struct
import time
import zlib
from ctypes import wintypes as wt

u32 = ctypes.WinDLL("user32", use_last_error=True)
g32 = ctypes.WinDLL("gdi32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)  # per-monitor, so rects are physical pixels
except Exception:
    u32.SetProcessDPIAware()

u32.GetForegroundWindow.restype = wt.HWND
u32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
u32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
u32.GetDpiForWindow.argtypes = [wt.HWND]
u32.GetDpiForWindow.restype = wt.UINT
u32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
u32.GetWindowLongW.restype = ctypes.c_long
u32.IsWindowVisible.argtypes = [wt.HWND]
u32.SetForegroundWindow.argtypes = [wt.HWND]

GWL_EXSTYLE, GWL_STYLE = -20, -16
WS_EX_TOPMOST, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, WS_MAXIMIZE_BOX = 0x8, 0x80, 0x08000000, 0x10000
WS_MINIMIZE = 0x20000000
EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def _text(fn, hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    fn(hwnd, buf, 256)
    return buf.value


def windows_of(pid: int | None = None, cls: str | None = None, visible_only: bool = True) -> list[int]:
    out: list[int] = []

    def cb(hwnd, _):
        if visible_only and not u32.IsWindowVisible(hwnd):
            return True
        if pid is not None:
            p = wt.DWORD()
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
            if p.value != pid:
                return True
        if cls is not None and _text(u32.GetClassNameW, hwnd) != cls:
            return True
        out.append(hwnd)
        return True

    u32.EnumWindows(EnumProc(cb), 0)
    return out


def rect(hwnd) -> tuple[int, int, int, int]:
    r = wt.RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def info(hwnd) -> dict:
    x, y, w, h = rect(hwnd)
    ex = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    st = u32.GetWindowLongW(hwnd, GWL_STYLE)
    return {
        "x": x, "y": y, "w": w, "h": h, "dpi": u32.GetDpiForWindow(hwnd),
        "visible": bool(u32.IsWindowVisible(hwnd)), "title": _text(u32.GetWindowTextW, hwnd),
        "class": _text(u32.GetClassNameW, hwnd), "topmost": bool(ex & WS_EX_TOPMOST),
        "toolwindow": bool(ex & WS_EX_TOOLWINDOW), "iconic": bool(st & WS_MINIMIZE),
        "maximized": bool(st & 0x01000000),
    }


class MONITORINFOEX(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD), ("name", wt.WCHAR * 32)]


def monitors() -> list[dict]:
    out: list[dict] = []
    MonProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HANDLE, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)

    def cb(h, _dc, _r, _l):
        mi = MONITORINFOEX()
        mi.cbSize = ctypes.sizeof(mi)
        u32.GetMonitorInfoW(h, ctypes.byref(mi))
        dx, dy = wt.UINT(), wt.UINT()
        try:
            ctypes.WinDLL("shcore").GetDpiForMonitor(h, 0, ctypes.byref(dx), ctypes.byref(dy))
            dpi = dx.value
        except Exception:
            dpi = 96
        b, w = mi.rcMonitor, mi.rcWork
        out.append({"name": mi.name, "primary": bool(mi.dwFlags & 1), "dpi": dpi,
                    "bounds": (b.left, b.top, b.right - b.left, b.bottom - b.top),
                    "work": (w.left, w.top, w.right - w.left, w.bottom - w.top)})
        return True

    u32.EnumDisplayMonitors(None, None, MonProc(cb), 0)
    return out


def foreground() -> int:
    return u32.GetForegroundWindow() or 0


# ---- input ------------------------------------------------------------------------------------

class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _U)]


def _send(*inputs: INPUT) -> None:
    arr = (INPUT * len(inputs))(*inputs)
    u32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def _mouse(flags: int) -> INPUT:
    return INPUT(0, _U(mi=MOUSEINPUT(0, 0, 0, flags, 0, 0)))


LEFT_DOWN, LEFT_UP, RIGHT_DOWN, RIGHT_UP = 0x2, 0x4, 0x8, 0x10


def move(x: int, y: int) -> None:
    u32.SetCursorPos(int(x), int(y))


def cursor() -> tuple[int, int]:
    p = wt.POINT()
    u32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def click(x: int, y: int, right: bool = False) -> None:
    move(x, y)
    time.sleep(0.05)
    _send(_mouse(RIGHT_DOWN if right else LEFT_DOWN))
    time.sleep(0.05)
    _send(_mouse(RIGHT_UP if right else LEFT_UP))


def drag(x0: int, y0: int, x1: int, y1: int, steps: int = 25, hold: bool = False) -> None:
    move(x0, y0)
    time.sleep(0.08)
    _send(_mouse(LEFT_DOWN))
    time.sleep(0.08)
    for i in range(1, steps + 1):
        move(x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps)
        time.sleep(0.02)
    time.sleep(0.15)
    if not hold:
        _send(_mouse(LEFT_UP))


def drag_path(points: list[tuple[float, float]], step_s: float = 0.02, hold: bool = False) -> None:
    """Press at the first point, move through the rest, release (unless hold)."""
    move(*points[0])
    time.sleep(0.1)
    _send(_mouse(LEFT_DOWN))
    time.sleep(0.1)
    for p in points[1:]:
        move(*p)
        time.sleep(step_s)
    time.sleep(0.15)
    if not hold:
        _send(_mouse(LEFT_UP))


def key_down(name: str) -> None:
    _send(INPUT(1, _U(ki=KEYBDINPUT(VK[name], 0, 0, 0, 0))))


def key_up(name: str) -> None:
    _send(INPUT(1, _U(ki=KEYBDINPUT(VK[name], 0, 2, 0, 0))))


def double_click(x: int, y: int) -> None:
    move(x, y)
    time.sleep(0.05)
    for _ in range(2):
        _send(_mouse(LEFT_DOWN))
        time.sleep(0.03)
        _send(_mouse(LEFT_UP))
        time.sleep(0.05)


def mouse_up() -> None:
    _send(_mouse(LEFT_UP))


VK = {"esc": 0x1B, "enter": 0x0D, "down": 0x28, "up": 0x26, "left": 0x25, "right": 0x27, "tab": 0x09, "alt": 0x12,
      "ctrl": 0x11, "l": 0x4C, "t": 0x54, "win": 0x5B}


def key(*names: str) -> None:
    codes = [VK[n] if n in VK else ord(n.upper()) for n in names]
    down = [INPUT(1, _U(ki=KEYBDINPUT(c, 0, 0, 0, 0))) for c in codes]
    up = [INPUT(1, _U(ki=KEYBDINPUT(c, 0, 2, 0, 0))) for c in reversed(codes)]
    _send(*down)
    time.sleep(0.04)
    _send(*up)


# ---- screen capture ---------------------------------------------------------------------------

class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
                ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]


def grab(x: int, y: int, w: int, h: int) -> bytes:
    """BGRA pixels of a screen rectangle (what DWM really shows, including transparency)."""
    w, h = max(1, w), max(1, h)
    sdc = u32.GetDC(None)
    mdc = g32.CreateCompatibleDC(sdc)
    bmp = g32.CreateCompatibleBitmap(sdc, w, h)
    g32.SelectObject(mdc, bmp)
    g32.BitBlt(mdc, 0, 0, w, h, sdc, x, y, 0x00CC0020 | 0x40000000)  # SRCCOPY | CAPTUREBLT
    bi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * h * 4)
    g32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0)
    g32.DeleteObject(bmp)
    g32.DeleteDC(mdc)
    u32.ReleaseDC(None, sdc)
    return buf.raw


def save_png(path: str, bgra: bytes, w: int, h: int) -> None:
    rows = bytearray()
    for r in range(h):
        row = bgra[r * w * 4:(r + 1) * w * 4]
        rgb = bytearray(w * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = row[2::4], row[1::4], row[0::4]
        rows += b"\x00" + rgb

    def chunk(t: bytes, d: bytes) -> bytes:
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)


def shot(path: str, x: int, y: int, w: int, h: int, pad: int = 0) -> None:
    x, y, w, h = x - pad, y - pad, w + 2 * pad, h + 2 * pad
    save_png(path, grab(x, y, w, h), w, h)


# ---- processes: CPU time and memory of the tile and the WebView2 processes under it ---------------

class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", wt.LONG),
                ("dwFlags", wt.DWORD), ("szExeFile", wt.WCHAR * 260)]


class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]


def process_tree(root: int) -> list[int]:
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    e = PROCESSENTRY32W()
    e.dwSize = ctypes.sizeof(e)
    parents: dict[int, list[int]] = {}
    ok = k32.Process32FirstW(snap, ctypes.byref(e))
    while ok:
        parents.setdefault(e.th32ParentProcessID, []).append(e.th32ProcessID)
        ok = k32.Process32NextW(snap, ctypes.byref(e))
    k32.CloseHandle(snap)
    out, todo = [], [root]
    while todo:
        p = todo.pop()
        out.append(p)
        todo += parents.get(p, [])
    return out


def usage(pids: list[int]) -> tuple[float, float]:
    """(CPU seconds used so far, working set in MB) summed over the processes."""
    cpu, mem = 0.0, 0
    for pid in pids:
        h = k32.OpenProcess(0x1000 | 0x0400 | 0x0010, False, pid)  # QUERY_LIMITED | QUERY | VM_READ
        if not h:
            continue
        c, x, kt, ut = wt.FILETIME(), wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
        if k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(x), ctypes.byref(kt), ctypes.byref(ut)):
            cpu += ((kt.dwHighDateTime << 32 | kt.dwLowDateTime) + (ut.dwHighDateTime << 32 | ut.dwLowDateTime)) / 1e7
        pmc = PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(pmc)
        if ctypes.WinDLL("psapi").GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            mem += pmc.WorkingSetSize
        k32.CloseHandle(h)
    return cpu, mem / 1048576
