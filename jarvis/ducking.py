"""Ducking: dip the PC audio while you talk to Jarvis and while it answers, then put it back.

Volume is read live from Voicemeeter and put back exactly, unless you changed it yourself
meanwhile (then your change wins). The original level is also written to state/duck.json, so
if Jarvis dies mid-duck the next start restores it instead of leaving the sound low.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from .config import PROJECT_ROOT, DuckingConfig
from .tools.voicemeeter import MIN_DB, Voicemeeter

log = logging.getLogger(__name__)

STATE_FILE = PROJECT_ROOT / "state" / "duck.json"


class Ducker:
    def __init__(self, cfg: DuckingConfig, vm: Voicemeeter, state_file: Path = STATE_FILE):
        self.cfg = cfg
        self.vm = vm
        self.state_file = state_file
        self._saved: dict[str, float] = {}  # target -> level before ducking
        self._applied: dict[str, float] = {}  # target -> level we set

    @property
    def active(self) -> bool:
        return bool(self._saved)

    def duck(self, db: float | None = None) -> bool:
        """Lower each target by `db` dB below where it was (default: the listening depth).
        Calling it again while ducked just moves to the new depth."""
        if not self.cfg.enabled:
            return True
        ok = True
        db = abs(self.cfg.db if db is None else db)
        for target in self.cfg.targets:
            try:
                if target not in self._saved:
                    now = self.vm.gain(target)
                    self._saved[target] = now
                    self._write()
                elif self.vm.gain(target) != self._applied.get(target):
                    continue  # you changed it while ducked: leave it alone
                level = round(max(MIN_DB, self._saved[target] - db), 1)
                self.vm.set_volume(target, level_db=level)
                self._applied[target] = level
            except Exception as e:  # Voicemeeter closed etc.: never get in the way of a command
                log.warning("Couldn't duck %s: %s", target, e)
                self._saved.pop(target, None)
                ok = False
        return ok

    def restore(self) -> bool:
        ok = True
        for target, original in list(self._saved.items()):
            try:
                if self.vm.gain(target) == self._applied.get(target, original):
                    self.vm.set_volume(target, level_db=original)
            except Exception as e:
                log.warning("Couldn't restore %s volume: %s", target, e)
                ok = False
        self._saved.clear()
        self._applied.clear()
        self._clear()
        return ok

    def recover(self) -> None:
        """After a crash: put back levels saved by an earlier run that never restored them."""
        try:
            saved = json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return
        for target, original in saved.items():
            try:
                if target in self.cfg.targets and isinstance(original, (int, float)):
                    self.vm.set_volume(target, level_db=float(original))
                    log.warning("Restored %s to %s dB after an earlier crash.", target, original)
            except Exception as e:
                log.warning("Couldn't restore %s after a crash: %s", target, e)
        self._clear()

    def _write(self) -> None:
        try:
            self.state_file.parent.mkdir(exist_ok=True)
            self.state_file.write_text(json.dumps(self._saved))
        except OSError as e:
            log.debug("Couldn't save duck state: %s", e)

    def _clear(self) -> None:
        try:
            self.state_file.unlink(missing_ok=True)
        except OSError:
            pass
