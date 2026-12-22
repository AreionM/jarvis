"""The log file handler keeps logging when Windows refuses the rotation rename."""
import logging

from jarvis.__main__ import _SafeRotatingFileHandler


def test_failed_rotation_keeps_logging(tmp_path, monkeypatch):
    path = tmp_path / "x.log"
    h = _SafeRotatingFileHandler(path, maxBytes=50, backupCount=1, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(message)s"))
    monkeypatch.setattr(h, "rotate", lambda *a: (_ for _ in ()).throw(PermissionError("in use")))
    lg = logging.Logger("t")
    lg.addHandler(h)
    for i in range(10):
        lg.warning("line %d with some padding to pass the size limit", i)
    h.close()
    assert "line 9" in path.read_text(encoding="utf-8")
