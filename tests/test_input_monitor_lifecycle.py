"""Monitor lifetime tests with inert thread workers, never real OS hooks."""

import threading
import sys
from types import SimpleNamespace as NS

import pytest

from openskydive.act import interrupt as I
from openskydive.safety.killswitch import KillSwitch


@pytest.mark.parametrize("failure", [False, True])
def test_unexpected_exit_after_ready_triggers_stop(monkeypatch, failure):
    release = threading.Event()

    def run(monitor):
        monitor._ready.set()
        assert release.wait(2)
        if failure:
            raise OSError("hook lost")

    monkeypatch.setattr(I, "sys", NS(platform="win32"))
    monkeypatch.setitem(sys.modules, "openskydive.act.interrupt_win", NS(run_hook=run))
    kill = KillSwitch()
    monitor = I.UserInputMonitor(kill).start()
    try:
        monitor.require_healthy()
    finally:
        release.set()
        monitor._thread.join(2)
    assert kill.stopped and monitor.error
    with pytest.raises(ValueError):
        monitor.require_healthy()


def test_unexpected_exit_at_startup_is_not_healthy(monkeypatch):
    monkeypatch.setattr(I, "sys", NS(platform="win32"))
    monkeypatch.setitem(sys.modules, "openskydive.act.interrupt_win", NS(run_hook=lambda m: m._ready.set()))
    kill = KillSwitch()
    monitor = I.UserInputMonitor(kill).start()
    monitor._thread.join(2)
    assert kill.stopped and monitor.error
    with pytest.raises(ValueError):
        monitor.require_healthy()


def test_expected_stop_does_not_report_hook_failure(monkeypatch):
    release = threading.Event()

    def run(monitor):
        monitor._ready.set()
        assert release.wait(2)

    def stop(monitor):
        assert monitor._stopping.is_set()
        release.set()
        monitor._thread.join(2)

    monkeypatch.setattr(I, "sys", NS(platform="win32"))
    monkeypatch.setitem(sys.modules, "openskydive.act.interrupt_win", NS(run_hook=run, stop_hook=stop))
    kill = KillSwitch()
    monitor = I.UserInputMonitor(kill).start()
    monitor.stop()
    assert not monitor._thread.is_alive() and not monitor.error and not kill.stopped
