import logging
import subprocess
import sys
import textwrap

from jarvis import crashlog, supervisor


def test_describe_exit_names_windows_crash_codes():
    assert crashlog.describe_exit(3221226356) == "heap corruption (0xC0000374)"
    assert crashlog.describe_exit(-1073740940) == "heap corruption (0xC0000374)"  # signed form
    assert crashlog.describe_exit(0xC0000005) == "access violation (0xC0000005)"
    assert crashlog.describe_exit(3) == ""


def test_report_for_picks_the_pid_and_its_last_report(tmp_path):
    log = tmp_path / "crash.log"
    log.write_text(textwrap.dedent("""\
        === Jarvis pid 10 started 2026-12-21 16:00:00 ===
        Windows fatal exception: code 0xc0000005

        Thread 0x1 (most recent call first):
          File "old.py", line 1 in x
        === Jarvis pid 20 started 2026-12-21 16:29:47 ===
        Windows fatal exception: code 0x80000001

        Thread 0x2 (most recent call first):
          File "handled.py", line 5 in y
        Windows fatal exception: code 0xc0000374

        Thread 0x3 (most recent call first):
          File "jarvis/tools/browsermedia.py", line 160 in _sessions
        === Jarvis pid 30 started 2026-12-21 16:38:20 ===
        """), encoding="utf-8")
    report = crashlog.report_for(20, log)
    assert report[0] == "Windows fatal exception: code 0xc0000374"
    assert any("browsermedia.py" in line for line in report)
    assert not any("handled.py" in line or "old.py" in line for line in report)
    assert "1 earlier report" in report[-1]
    assert crashlog.report_for(30, log) == []
    assert crashlog.report_for(99, log) == []


def test_report_for_reads_the_rotated_file(tmp_path):
    (tmp_path / "crash.log.1").write_text(
        "=== Jarvis pid 7 started x ===\nFatal Python error: Segmentation fault\n", encoding="utf-8")
    assert crashlog.report_for(7, tmp_path / "crash.log") == ["Fatal Python error: Segmentation fault"]


def test_a_real_native_crash_lands_in_the_log(tmp_path):
    log = tmp_path / "crash.log"
    code = textwrap.dedent(f"""
        import ctypes, threading
        from pathlib import Path
        from jarvis import crashlog
        assert crashlog.enable(Path({str(log)!r}))
        def poll_browser_media():
            ctypes.string_at(0)  # read address 0: a native crash, no Python exception
        t = threading.Thread(target=poll_browser_media)
        t.start(); t.join()
    """)
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=60)
    assert proc.returncode != 0
    report = crashlog.report_for(_pid_in(log), log)
    text = "\n".join(report)
    assert report and report[0].startswith(crashlog.REPORT_STARTS)
    assert "poll_browser_media" in text


def _pid_in(log):
    first = log.read_text(encoding="utf-8").splitlines()[0]
    return int(first.split("pid ")[1].split()[0])


def test_enable_rotates_a_big_log(tmp_path):
    log = tmp_path / "crash.log"
    log.write_text("x" * (crashlog.MAX_BYTES + 1), encoding="utf-8")
    assert crashlog.enable(log)
    assert (tmp_path / "crash.log.1").stat().st_size > crashlog.MAX_BYTES
    assert log.read_text(encoding="utf-8").startswith("=== Jarvis pid ")


def test_supervisor_logs_the_crash_report(caplog):
    codes = [(3221226356, 42), 0]
    asked = []

    def report(pid):
        asked.append(pid)
        return ["Windows fatal exception: code 0xc0000374", "Thread 0x3 (most recent call first):"]

    with caplog.at_level(logging.WARNING, logger="jarvis.supervisor"):
        assert supervisor.supervise(["x"], start=lambda c: codes.pop(0), sleep=lambda s: None,
                                    crash_report=report) == 0
    assert asked == [42]
    text = caplog.text
    assert "Jarvis stopped unexpectedly (exit 3221226356, heap corruption (0xC0000374))" in text
    assert "Crash report for pid 42" in text and "0xc0000374" in text


def test_supervisor_says_when_there_is_no_report(caplog):
    codes = [(5, 42), 0]
    with caplog.at_level(logging.WARNING, logger="jarvis.supervisor"):
        supervisor.supervise(["x"], start=lambda c: codes.pop(0), sleep=lambda s: None, crash_report=lambda p: [])
    assert "No crash report from Jarvis (pid 42)" in caplog.text


def test_supervisor_survives_a_broken_report(caplog):
    codes = [(5, 42), 0]

    def broken(pid):
        raise ValueError("bad file")

    assert supervisor.supervise(["x"], start=lambda c: codes.pop(0), sleep=lambda s: None, crash_report=broken) == 0
