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
