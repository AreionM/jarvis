# Native crashes: what happened, what changed, how to read the next one

## 2026-12-21: heap corruption after 8 minutes idle

The watchdog logged `Jarvis stopped unexpectedly (exit 3221226356)` and restarted Jarvis.
3221226356 is `0xC0000374`, Windows' "heap corruption" code. Python wrote no traceback, because the
crash was inside native code.

What the evidence showed:

- **No command was running.** `commands.jsonl` had nothing in that window; Jarvis was listening and
  the tile was polling (music card, temperatures, Steam).
- **Windows Error Reporting** named `ntdll.dll` with `0xc0000374`: the heap manager noticing the damage,
  not who caused it.
- **The crash dump** (`%LOCALAPPDATA%\CrashDumps\pythonw.exe.<pid>.dmp`, read with
  `scripts/crashstack.py`) showed the faulting thread inside `AudioSes.dll` (the Windows audio session
  manager) and `rpcrt4.dll`, called through `_ctypes` from Python, with PortAudio (`libportaudio64bit.dll`)
  and cffi lower on the same stack: PortAudio's mic thread, running Jarvis's audio callback.

The only code that talks to `AudioSes` is the browser music card's volume (`pycaw`, built on `comtypes`,
in `jarvis/tools/browsermedia.py`), asked on every tile poll while a browser tab plays media.
Those mixer objects were made on the tile's poll thread, which `comtypes` had made a
single-threaded COM apartment when it was first imported there. A `comtypes` pointer calls
`Release()` when Python frees it. If it is caught in a reference cycle, Python's garbage collector frees
it on whichever thread happens to trigger a collection, here the mic thread. Releasing a COM object
from a different apartment than the one that made it is undefined behaviour, and it fits this
crash exactly: a `Release` through `rpcrt4` into `AudioSes` on the wrong thread.

This is the likely cause, not a proven one: the dump has no Python frames, and the stack was read by
scanning for return addresses.

## What changed

- **One COM thread** (`jarvis/comthread.py`). Every call that makes or uses Windows media-control or
  mixer objects (`BrowserMedia.snapshot/control/volume/set_volume`) runs there. The thread joins the
  multi-threaded apartment before `comtypes` is imported (`sys.coinit_flags`). Only plain values leave
  it. After each job it runs a garbage collection, and it clears the locals of a failed job's traceback,
  so COM objects are released on that thread and nowhere else.
- **Fewer mixer calls:** the browser's volume is read at most every 5 s (`VOLUME_CACHE_S`), and not at
  all when no browser tab is playing media.
- **Crash reports** (`jarvis/crashlog.py`): `jarvis run` and `jarvis listen` turn on Python's
  `faulthandler`, writing to `logs/crash.log`. A native crash now leaves every thread's Python stack
  there. The watchdog names the exit code ("heap corruption (0xC0000374)") and copies that process's
  report into `jarvis.log` under its "stopped unexpectedly" line. faulthandler also logs exceptions a DLL
  raises and handles itself, so `crash.log` can have entries from runs that didn't crash; only the
  report of a process that really ended is copied.

## Reading the next crash

1. `logs/jarvis.log`: the watchdog's line, then "Crash report for pid N". The `Thread 0x...` block
   marked `Current thread` is the one that crashed; its Python stack names the Jarvis function.
2. Heap corruption is often noticed later than it happens, so the crashing thread may be a victim.
   For a stack of the native modules, read the dump without a debugger:

   ```powershell
   uv run --no-project --with minidump python scripts\crashstack.py "$env:LOCALAPPDATA\CrashDumps\pythonw.exe.<pid>.dmp"
   ```

   It prints only module names, versions and offsets. Don't share the `.dmp` itself: it holds
   memory from the process.
3. If it keeps happening with a different stack, turn on full page heap for `pythonw.exe`
   (`gflags /p /enable pythonw.exe /full`, from the Windows SDK debugging tools, as admin). The crash
   then happens at the bad write itself. Turn it off afterwards (`/disable`): it costs a lot of memory.
