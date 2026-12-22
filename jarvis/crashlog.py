"""Evidence for crashes that Python can't catch.

A crash inside native code (a DLL such as onnxruntime, PortAudio or a Windows component) ends the
process without a Python traceback, so jarvis.log only shows the watchdog's "stopped unexpectedly".
`enable()` turns on Python's faulthandler, writing to logs/crash.log: when Windows raises a fatal
exception (access violation, heap corruption, ...) it writes the Python stack of every thread first,
which says what each thread was doing. The watchdog (`supervisor.py`) then copies that report
into jarvis.log next to its "stopped unexpectedly" line.

faulthandler on Windows also sees exceptions that a DLL raises and then handles itself, so an entry
in crash.log is only a crash when the process really ended; the watchdog only reports those.
"""

from __future__ import annotations

import faulthandler
import os
import time
from pathlib import Path
from typing import IO

from .config import LOG_DIR

CRASH_LOG = LOG_DIR / "crash.log"
MAX_BYTES = 1_000_000
HEADER = "=== Jarvis pid {pid} started {when} ==="
REPORT_MAX_LINES = 120
REPORT_STARTS = ("Windows fatal exception", "Fatal Python error")

# Windows exit codes worth naming (NTSTATUS values seen as unsigned exit codes).
EXIT_NAMES = {
    0xC0000005: "access violation",
    0xC0000374: "heap corruption",
    0xC0000409: "stack buffer overrun / fail-fast",
    0xC00000FD: "stack overflow",
    0xC000001D: "illegal instruction",
    0xC0000420: "assertion failure",
    0x40000015: "abort()",
    0xC0000602: "fail-fast exception",
}

_file: IO[str] | None = None


def describe_exit(code: int) -> str:
    """'heap corruption (0xC0000374)' for a known Windows crash code, else ''."""
    unsigned = code & 0xFFFFFFFF
    name = EXIT_NAMES.get(unsigned)
    return f"{name} (0x{unsigned:08X})" if name else ""


def enable(path: Path = CRASH_LOG) -> bool:
    """Write fatal-error stacks of all threads to `path` for the rest of this process. False if it can't."""
    global _file
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.exists() and path.stat().st_size > MAX_BYTES:
                path.replace(path.with_name(path.name + ".1"))
        except OSError:
            pass  # locked by another program: keep appending rather than lose crash reports
        f = path.open("a", encoding="utf-8")
        f.write(HEADER.format(pid=os.getpid(), when=time.strftime("%Y-%m-%d %H:%M:%S")) + "\n")
        f.flush()
        faulthandler.enable(file=f, all_threads=True)
    except (OSError, ValueError, RuntimeError):
        return False
    _file = f  # kept open: faulthandler writes to its file descriptor at crash time
    return True


# How faulthandler names Windows exceptions; others are written as "code 0x...".
FAULTHANDLER_NAMES = {
    0xC0000005: "access violation",
    0xC000008E: "float divide by zero",
    0xC0000091: "float overflow",
    0xC0000094: "int divide by zero",
    0xC000001D: "illegal instruction",
    0xC0000006: "in page error",
    0xC00000FD: "stack overflow",
}


def _matches(line: str, code: int) -> bool:
    unsigned = code & 0xFFFFFFFF
    name = FAULTHANDLER_NAMES.get(unsigned)
    return f"code 0x{unsigned:08x}" in line.lower() or bool(name and line.endswith(name))


def report_for(pid: int, code: int | None = None, path: Path = CRASH_LOG,
               max_lines: int = REPORT_MAX_LINES) -> list[str]:
    """The fatal-error lines faulthandler wrote for process `pid` (empty when it wrote none).
    With the exit `code`, the report for that exception is picked; if there is none, the last one
    is returned under a warning that it may be a handled exception and not the crash."""
    marker = HEADER.split("{when}")[0].format(pid=pid)
    lines: list[str] = []
    for p in (path, path.with_name(path.name + ".1")):
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        start = text.rfind(marker)
        if start < 0:
            continue
        block = text[start:].splitlines()[1:]
        end = next((i for i, line in enumerate(block) if line.startswith("=== Jarvis pid ")), len(block))
        lines = [line for line in block[:end] if line.strip()]
        break
    starts = [i for i, line in enumerate(lines) if line.startswith(REPORT_STARTS)]
    if not starts:
        return []
    warning = None
    pick = starts[-1]
    if code is not None and not lines[pick].startswith("Fatal Python error"):
        same = [i for i in starts if _matches(lines[i], code)]
        if same:
            pick = same[-1]
        else:
            warning = ("(no report for this exit code; this is the last exception logged in the run, "
                       "possibly one a DLL handled itself, so it may be unrelated)")
    others = len(starts) - 1
    end = next((i for i in starts if i > pick), len(lines))
    lines = lines[pick:end]
    if len(lines) > max_lines:
        lines = lines[:max_lines] + ["..."]
    if warning:
        lines.insert(0, warning)
    if others:
        lines.append(f"({others} other report(s) from this run in {path.name})")
    return lines
