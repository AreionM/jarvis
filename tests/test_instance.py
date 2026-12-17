import subprocess
import sys

import pytest

from jarvis import instance


def test_second_holder_is_refused_and_release_frees_it(tmp_path):
    path = tmp_path / "x.lock"
    first = instance.acquire(path)
    assert first is not None
    assert instance.is_running(path)
    assert instance.acquire(path) is None
    first.release()
    assert not instance.is_running(path)


@pytest.mark.skipif(sys.platform == "win32", reason="same-process flock semantics differ")
def test_lock_is_dropped_when_the_process_dies(tmp_path):
    path = tmp_path / "y.lock"
    code = ("import sys; from jarvis import instance; from pathlib import Path; "
            "h = instance.acquire(Path(sys.argv[1])); assert h; print('held', flush=True); import os; os._exit(1)")
    out = subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True, text=True)
    assert "held" in out.stdout
    assert not instance.is_running(path)
