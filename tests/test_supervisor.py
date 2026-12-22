from jarvis import supervisor


def run_with(codes, times=None, max_restarts=None):
    codes, sleeps = list(codes), []
    clock = iter(times or [i * 1.0 for i in range(100)])
    started = []

    def start(cmd):
        started.append(cmd)
        return codes.pop(0)

    result = supervisor.supervise(["x"], start=start, sleep=sleeps.append, clock=lambda: next(clock),
                                  max_restarts=max_restarts)
    return result, len(started), sleeps


def test_clean_quit_is_not_restarted():
    assert run_with([0]) == (0, 1, [])


def test_crash_restarts_with_growing_wait():
    result, runs, sleeps = run_with([1, 1, 1, 0])
    assert (result, runs, sleeps) == (0, 4, [2.0, 4.0, 8.0])


def test_wait_resets_after_a_healthy_run():
    # Second run lasts 100 s, so the back-off starts over.
    result, runs, sleeps = run_with([1, 1, 1, 0], times=[0, 1, 2, 3, 4, 104, 105, 106])
    assert sleeps == [2.0, 4.0, 2.0]


def test_wait_is_capped():
    _, _, sleeps = run_with([1] * 10 + [0])
    assert max(sleeps) == supervisor.MAX_DELAY_S


def test_gives_up_when_asked_to():
    assert run_with([1, 1, 1], max_restarts=2)[0] == 1


def test_child_command_has_no_restart_flag():
    cmd = supervisor.child_command("c.toml")
    assert cmd[-2:] == ["run", "--no-restart"] and "c.toml" in cmd


def test_detaches_only_from_a_console_on_windows():
    assert supervisor.should_detach("win32", r"C:\py\python.exe", False, False)
    assert not supervisor.should_detach("win32", r"C:\py\pythonw.exe", False, False)  # already windowless
    assert not supervisor.should_detach("win32", r"C:\py\python.exe", True, False)  # --foreground
    assert not supervisor.should_detach("win32", r"C:\py\python.exe", False, True)  # the watchdog's child
    assert not supervisor.should_detach("linux", "/usr/bin/python", False, False)


def test_detach_command_keeps_config_and_runs_with_restart(tmp_path):
    cmd = supervisor.detach_command("c.toml", str(tmp_path / "python.exe"))
    assert cmd[-1] == "run"
    assert "--no-restart" not in cmd and "c.toml" in cmd


def test_restart_asked_for_starts_again_at_once(monkeypatch):
    monkeypatch.setenv(supervisor.SUPERVISED_ENV, "0")
    result, runs, sleeps = run_with([supervisor.RESTART_EXIT, 1, supervisor.RESTART_EXIT, 0])
    assert (result, runs) == (0, 4)
    assert sleeps == [0.5, 2.0, 0.5]  # no back-off for a restart, and it resets the back-off


def test_child_knows_it_is_supervised(monkeypatch):
    import os

    monkeypatch.setenv(supervisor.SUPERVISED_ENV, "0")
    assert not supervisor.supervised()
    seen = {}

    class FakeProc:
        pid = 5

        def __init__(self, cmd, creationflags=0, env=None):
            seen.update(env or {})

        def wait(self):
            return 0

    monkeypatch.setattr(supervisor.subprocess, "Popen", FakeProc)
    assert supervisor.supervise(["x"], sleep=lambda s: None) == 0
    assert seen[supervisor.SUPERVISED_ENV] == "1"
    assert os.environ[supervisor.SUPERVISED_ENV] == "0"  # the watchdog itself is not marked
