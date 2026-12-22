import threading
import time

import pytest

from jarvis.comthread import ComThread
from jarvis.tools.browsermedia import BrowserMedia


def test_jobs_run_on_one_thread_and_return_values():
    com = ComThread(init_com=False)
    names = {com.run(lambda: threading.current_thread().name) for _ in range(5)}
    assert names == {"com-worker"}


def test_exceptions_reach_the_caller():
    com = ComThread(init_com=False)

    def boom():
        raise ValueError("nope")

    with pytest.raises(ValueError):
        com.run(boom)
    assert com.run(lambda: 3) == 3  # still working


def test_a_job_can_use_the_thread_again():
    com = ComThread(init_com=False)
    assert com.run(lambda: com.run(lambda: "inner")) == "inner"


def test_cyclic_garbage_made_by_a_job_is_freed_on_the_com_thread():
    com = ComThread(init_com=False)
    freed_on = []

    class ComObject:  # stands in for a comtypes pointer: Release() happens in __del__
        def __del__(self):
            freed_on.append(threading.current_thread().name)

    def job():
        a, b = ComObject(), ComObject()
        a.other, b.other = b, a  # a cycle: only the garbage collector frees it
        return "ok"

    assert com.run(job, collect=True) == "ok"
    assert freed_on == ["com-worker", "com-worker"]


def test_browser_media_uses_the_com_thread(monkeypatch):
    monkeypatch.setattr("sys.platform", "win32")
    seen = []

    class Vol:
        def GetMasterVolume(self):
            seen.append(threading.current_thread().name)
            return 0.5

        def SetMasterVolume(self, v, ctx):
            seen.append(threading.current_thread().name)

    class Sess:
        SimpleAudioVolume = Vol()

    tab = {"app": "Opera", "title": "Lofi", "artist": "", "status": 4, "session": object(),
           "position_ms": 0, "duration_ms": 1000}

    def sessions():
        seen.append(threading.current_thread().name)
        return [tab]

    b = BrowserMedia(sessions=sessions, volume_sessions=lambda: [Sess()], com=ComThread(init_com=False))
    snap = b.snapshot()
    assert snap is not None and snap["volume_pct"] == 50 and "session" not in snap
    assert b.set_volume(30) == 30
    assert seen and set(seen) == {"com-worker"}


def test_browser_volume_is_read_at_most_every_few_seconds(monkeypatch):
    now = [0.0]
    reads = []

    class Vol:
        def GetMasterVolume(self):
            reads.append(now[0])
            return 0.4

    class Sess:
        SimpleAudioVolume = Vol()

    b = BrowserMedia(sessions=lambda: [], volume_sessions=lambda: [Sess()], com=ComThread(init_com=False),
                     clock=lambda: now[0])
    assert b.volume() == 40
    now[0] = 2.0
    assert b.volume() == 40
    now[0] = 6.0
    assert b.volume() == 40
    assert reads == [0.0, 6.0]


def test_a_failed_job_frees_its_objects_on_the_com_thread():
    com = ComThread(init_com=False)
    freed_on = []

    class ComObject:
        def __del__(self):
            freed_on.append(threading.current_thread().name)

    def job():
        obj = ComObject()  # noqa: F841 - held by the frame the traceback points at
        try:
            raise OSError("mixer gone")
        except OSError as e:
            raise RuntimeError("wrapped") from e

    with pytest.raises(RuntimeError) as info:
        com.run(job)
    assert freed_on == ["com-worker"]
    assert info.value.__cause__ is not None  # the error itself still reaches the caller


def test_a_timed_out_job_is_dropped_and_a_stuck_thread_fails_fast():
    com = ComThread(init_com=False)
    release = threading.Event()
    ran = []
    with pytest.raises(TimeoutError):
        com.run(lambda: release.wait(5), timeout=0.2)  # stuck in a "COM call"
    time.sleep(0.1)  # now past the stuck job's own timeout
    began = time.monotonic()
    with pytest.raises(TimeoutError):
        com.run(lambda: ran.append("late pause"), timeout=5)
    assert time.monotonic() - began < 1  # failed at once instead of waiting 5 s
    release.set()
    while com._busy_since is not None:
        time.sleep(0.01)
    assert com.run(lambda: "ok") == "ok"
    assert ran == []  # the timed-out request never ran later


def test_a_queued_job_that_times_out_never_runs():
    com = ComThread(init_com=False)
    release = threading.Event()
    ran = []
    t = threading.Thread(target=lambda: com.run(lambda: release.wait(5), timeout=10))
    t.start()
    while com._busy_since is None:
        pass
    with pytest.raises(TimeoutError):
        com.run(lambda: ran.append(1), timeout=0.1)
    release.set()
    t.join()
    assert com.run(lambda: "ok") == "ok" and ran == []


def test_one_broken_browser_session_doesnt_stop_the_volume():
    class Good:
        def __init__(self):
            self.v = 0.3

        def GetMasterVolume(self):
            return self.v

        def SetMasterVolume(self, v, ctx):
            self.v = v

    class Gone:
        def GetMasterVolume(self):
            raise OSError("session ended")

        def SetMasterVolume(self, v, ctx):
            raise OSError("session ended")

    good = Good()
    sessions = [type("S", (), {"SimpleAudioVolume": Gone()})(), type("S", (), {"SimpleAudioVolume": good})()]
    b = BrowserMedia(sessions=lambda: [], volume_sessions=lambda: sessions, com=ComThread(init_com=False))
    assert b.volume() == 30
    assert b.set_volume(50) == 50 and good.v == 0.5
    only_gone = BrowserMedia(sessions=lambda: [], volume_sessions=lambda: sessions[:1], com=ComThread(init_com=False))
    with pytest.raises(Exception, match="can't reach"):
        only_gone.set_volume(50)
