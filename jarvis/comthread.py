"""One thread that owns Jarvis's Windows COM objects (the audio mixer through pycaw, media controls).

Why: on 2026-12-21 Jarvis died with heap corruption (0xC0000374) inside AudioSes.dll, reached from
a COM call made through ctypes, on PortAudio's mic thread. The mixer objects were made on the tile's
poll thread (which comtypes had turned into a single-threaded apartment), so a Release() from the mic
thread, when Python's garbage collector happened to free them there, crossed COM apartments. That is
undefined behaviour in COM and fits the crash.

So every COM object is now made, used and freed on this one thread:
- the thread joins the multi-threaded apartment before comtypes is imported (`sys.coinit_flags`),
- callers hand it a function and get plain Python values back (never a COM object),
- after a job that touched COM, a garbage collection runs here, so anything caught in a reference
  cycle is released on this thread instead of whichever thread the collector runs on next.
"""

from __future__ import annotations

import gc
import logging
import queue
import sys
import threading
import traceback
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any, TypeVar

log = logging.getLogger(__name__)

T = TypeVar("T")
COINIT_MULTITHREADED = 0x0
DEFAULT_TIMEOUT_S = 10.0


class ComThread:
    def __init__(self, name: str = "com-worker", init_com: bool | None = None):
        self.name = name
        self._init_com = sys.platform == "win32" if init_com is None else init_com
        self._jobs: queue.SimpleQueue[tuple[Callable[[], Any], Future, bool]] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def on_thread(self) -> bool:
        return threading.current_thread() is self._thread

    def run(self, fn: Callable[[], T], timeout: float | None = DEFAULT_TIMEOUT_S, collect: bool = True) -> T:
        """Run `fn` on the COM thread and return its result (or raise its exception).
        `collect`: run a garbage collection there afterwards. TimeoutError if it takes too long."""
        if self.on_thread():
            return fn()
        self._ensure_started()
        done: Future = Future()
        self._jobs.put((fn, done, collect))
        return done.result(timeout)

    def _ensure_started(self) -> None:
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._loop, name=self.name, daemon=True)
                self._thread.start()

    def _loop(self) -> None:
        if self._init_com:
            _join_mta()
        while True:
            fn, done, collect = self._jobs.get()
            if not done.set_running_or_notify_cancel():
                continue
            ok, value = True, None
            try:
                value = fn()
            except BaseException as e:  # handed to the caller, who decides
                ok, value = False, e
                _drop_locals(e)
            del fn
            if collect:
                gc.collect()  # before answering, so the caller never races the clean-up
            if ok:
                done.set_result(value)
            else:
                done.set_exception(value)
            del value


def _drop_locals(exc: BaseException) -> None:
    """A traceback keeps its frames' local variables (COM objects among them) alive; clear them here
    so they are freed on this thread, not on the caller's when it drops the exception."""
    seen: set[int] = set()
    todo: list[BaseException | None] = [exc]
    while todo:
        e = todo.pop()
        if e is None or id(e) in seen:
            continue
        seen.add(id(e))
        if e.__traceback__ is not None:
            traceback.clear_frames(e.__traceback__)
        todo += [e.__cause__, e.__context__]


def _join_mta() -> None:
    """Make this thread part of COM's multi-threaded apartment, and make comtypes agree when it is
    imported (comtypes initialises COM on the thread that first imports it)."""
    if "comtypes" in sys.modules:
        log.warning("comtypes was imported before the COM thread started; its first thread keeps its apartment")
    setattr(sys, "coinit_flags", COINIT_MULTITHREADED)  # noqa: B010 - read by comtypes at import
    try:
        import ctypes

        hr = ctypes.windll.ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
        if hr not in (0, 1):  # S_OK, S_FALSE
            log.warning("CoInitializeEx on the COM thread returned 0x%08X", hr & 0xFFFFFFFF)
    except Exception as e:
        log.warning("Couldn't initialise COM on the COM thread: %s", e)


_shared: ComThread | None = None
_shared_lock = threading.Lock()


def shared() -> ComThread:
    """The process's COM thread."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = ComThread()
        return _shared
