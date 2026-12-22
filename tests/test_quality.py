"""Timing, bench and selftest (v1.0.5). No hardware or models needed."""

import json

import pytest

from jarvis import bench, selftest
from jarvis.commandlog import CommandLog
from jarvis.commands import CommandHandler
from jarvis.config import DEFAULT_CONFIG_PATH, load_config
from jarvis.timing import Stopwatch
from jarvis.tools import Toolbox
from jarvis.tools.media import Media
from jarvis.wake import Detection

from .test_feedback import FakeMic, FakeSTT, loop  # noqa: F401  (fixture)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_stopwatch_adds_stages_and_total():
    clock = Clock()
    sw = Stopwatch(clock)
    with sw.stage("stt"):
        clock.t += 0.5
    sw.add("brain", 1.25)
    sw.add("brain", 0.25)
    clock.t += 1.0
    assert sw.as_dict() == {"stt": 0.5, "brain": 1.5, "total": 1.5}


def test_fast_path_logs_tool_timing(tmp_path):
    cfg = load_config(DEFAULT_CONFIG_PATH)
    log = CommandLog(tmp_path / "c.jsonl")
    handler = CommandHandler(Toolbox(cfg, media=Media(send=lambda vk: None)), commands=log)
    out = handler.handle("skip", typed=True)
    assert out.route == "fast" and "tools" in out.timings and "brain" not in out.timings
    entry = json.loads((tmp_path / "c.jsonl").read_text(encoding="utf-8"))
    assert entry["timings"]["tools"] >= 0 and entry["typed"] is True


def test_voice_command_logs_every_stage(loop):  # noqa: F811
    written = []
    loop.handler.commands = type("Log", (), {"write": lambda self, **kw: written.append(kw)})()
    loop.stt = FakeSTT("turn it down")
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    assert len(written) == 1
    t = written[0]["timings"]
    assert {"record", "stt", "tools", "after_speech", "reply", "total"} <= set(t)
    # after_speech = end-of-speech silence + transcription (0.1 s from the fake) + handling
    assert t["after_speech"] >= loop.cfg.record.end_silence_s + 0.1
    assert written[0]["wake_score"] == 0.9


def test_no_speech_is_logged_with_timings(loop):  # noqa: F811
    written = []
    loop.commands = type("Log", (), {"write": lambda self, **kw: written.append(kw)})()
    loop.vad.is_speech = lambda frame: False
    loop.cfg.record.start_timeout_s = 0.4
    loop._command(FakeMic(), Detection('hey_jarvis', 0.5, 0.5))
    assert written[0]["outcome"] == "no_speech" and "record" in written[0]["timings"]


def test_bench_flags_values_over_budget():
    res = bench.BenchResult({"wake_frame_ms": 1.0, "ram_mb": 99999.0})
    assert res.over_budget() == ["ram_mb"]
    text = bench.format_result(res, {"values": {"wake_frame_ms": 2.0}})
    assert "OVER" in text and "2.00" in text and "Over budget: ram_mb" in text


def test_bench_save_returns_previous_run_of_same_kind(tmp_path):
    path = tmp_path / "bench.jsonl"
    assert bench.save(bench.BenchResult({"route_ms": 1.0}), path, quick=True) is None
    bench.save(bench.BenchResult({"route_ms": 9.0}), path, quick=False)
    prev = bench.save(bench.BenchResult({"route_ms": 2.0}), path, quick=True)
    assert prev is not None and prev["values"]["route_ms"] == 1.0


def test_log_summary_by_route():
    entries = [
        {"route": "fast", "timings": {"stt": 0.5, "total": 1.0}},
        {"route": "fast", "timings": {"stt": 0.7, "total": 1.2}},
        {"route": "claude", "timings": {"brain": 4.0}},
        {"route": "fast"},  # older entry without timings
    ]
    summary = bench.summarise_log(entries)
    assert summary["fast"]["stt"] == [0.5, 0.7] and summary["claude"]["brain"] == [4.0]
    text = bench.format_log_summary(summary)
    assert "fast (2 commands)" in text and "claude (1 commands)" in text
    assert "No timed commands" in bench.format_log_summary({})


def test_selftest_keeps_going_after_a_crashing_check():
    cfg = load_config(DEFAULT_CONFIG_PATH)

    def boom(c):
        raise RuntimeError("driver exploded")

    results = selftest.run_checks(cfg, [("A", boom), ("B", lambda c: selftest.Check("B", selftest.PASS, "fine"))])
    assert [r.status for r in results] == ["FAIL", "PASS"]
    assert "driver exploded" in results[0].detail


def test_selftest_skips_everything_without_config():
    results = selftest.run_checks(None, [("A", lambda c: selftest.Check("A", selftest.PASS, ""))])
    assert results[0].status == "FAIL" and "config" in results[0].detail


@pytest.mark.parametrize("command, status", [("taskmgr.exe", "PASS"), ('"Z:/nope/missing.exe"', "WARN")])
def test_selftest_apps(command, status, monkeypatch):
    cfg = load_config(DEFAULT_CONFIG_PATH)
    cfg.apps = {"thing": command}
    monkeypatch.setattr(selftest.shutil, "which", lambda exe: exe if exe == "taskmgr.exe" else None)
    assert selftest.check_apps(cfg).status == status


def test_selftest_warns_about_api_key_env_var(monkeypatch):
    cfg = load_config(DEFAULT_CONFIG_PATH)
    from jarvis import creds

    monkeypatch.setattr(creds, "is_set", lambda name: True)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert selftest.check_keys(cfg).status == "WARN"


def test_confirmed_close_logs_command_then_answer(loop):  # noqa: F811
    from jarvis.brain import Decision
    from jarvis.router import Call

    written = []
    loop.handler.commands = type("Log", (), {"write": lambda self, **kw: written.append(kw)})()
    loop.commands = loop.handler.commands
    loop.handler._brain = type("B", (), {"decide": lambda self, t, context="", run_tool=None: Decision(calls=[Call("close_app", {"name": "notepad"})])})()
    loop.stt = FakeSTT("get rid of notepad", "yes")
    loop._command(FakeMic(), Detection('hey_jarvis', 0.9, 0.9))
    assert [w["route"] for w in written] == ["claude", "confirm"]
    assert "brain" in written[0]["timings"] and written[1]["ok"] is True


def test_offline_route_records_time_spent_on_claude(tmp_path):
    from jarvis.brain import BrainError

    cfg = load_config(DEFAULT_CONFIG_PATH)

    class Down:
        def decide(self, text, context="", run_tool=None):
            raise BrainError("I can't reach Claude.")

    handler = CommandHandler(Toolbox(cfg), brain=Down())
    out = handler.process("who won the game last night")
    assert out.route == "error" and "brain" in out.timings


def test_log_keeps_given_timestamp(tmp_path):
    log = CommandLog(tmp_path / "c.jsonl")
    log.write(ts="2026-01-01T00:00:00+00:00", text="x")
    assert json.loads((tmp_path / "c.jsonl").read_text(encoding="utf-8"))["ts"].startswith("2026-01-01")


@pytest.mark.parametrize("cmdline, running", [
    (["C:/proj/.venv/Scripts/pythonw.exe", "-m", "jarvis", "run"], True),
    (["C:\\proj\\.venv\\Scripts\\jarvis.exe", "listen"], True),
    (["uv", "run", "jarvis", "listen"], True),
    (["python", "-m", "jarvis", "selftest"], False),
    (["python", "-m", "jarvis", "tool", "spotify", "now"], False),
    (["python", "C:/other/jarvis_runtime.py", "run"], False),
    (["python", "-m", "pytest"], False),
])
def test_one_copy_matches_only_listening_jarvis(cmdline, running):
    assert selftest.is_jarvis_loop(cmdline) is running
