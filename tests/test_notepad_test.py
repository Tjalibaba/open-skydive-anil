"""Exercise the actual target guard/executor with fake Win32 APIs, never OS input."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from openskydive.act import notepad_test as N
from openskydive.act.events import OSEvent
from openskydive.act.executor import Executor
from openskydive.clock import SessionClock
from openskydive.commands import parse_line
from openskydive.safety.killswitch import KillSwitch


@pytest.fixture
def native(monkeypatch):
    def pid(_window, result):
        result._obj.value = 56
        return 1

    def image(_handle, _flags, buf, _size):
        buf.value = r"C:\Windows\System32\notepad.exe"
        return 1

    def times(_handle, created, *_):
        created._obj.dwLowDateTime = 123
        return 1

    user = NS(
        GetWindowThreadProcessId=Mock(side_effect=pid),
        GetAncestor=Mock(return_value=500),
        GetForegroundWindow=Mock(return_value=500),
    )
    kernel = NS(
        OpenProcess=Mock(return_value=1),
        CloseHandle=Mock(return_value=1),
        QueryFullProcessImageNameW=Mock(side_effect=image),
        GetProcessTimes=Mock(side_effect=times),
    )
    monkeypatch.setattr(N.ctypes, "WinDLL", lambda name, **_: user if name == "user32" else kernel, raising=False)
    monkeypatch.setattr(N, "notepad_editors", lambda: {600: 0})
    monkeypatch.setattr(N, "focused_notepad", lambda _window: (600, 0))
    write = Mock()
    monkeypatch.setattr(N, "_editor_message", write)
    return user, kernel, write


def test_binding_reads_real_process_identity_and_releases_handle(native):
    _, kernel, _ = native
    target = N.NotepadTarget(56)
    assert target.bound == N.Identity(56, 123, r"c:\windows\system32\notepad.exe", 500, 600)
    target.check()
    assert kernel.CloseHandle.call_count == 2


@pytest.mark.parametrize("editors", [{}, {600: 3}, {600: 0, 601: 0}])
def test_unknown_nonblank_or_ambiguous_editor_is_refused(native, monkeypatch, editors):
    monkeypatch.setattr(N, "notepad_editors", lambda: editors)
    with pytest.raises(ValueError, match="exactly one"):
        N.NotepadTarget(56)


def test_process_name_is_checked_from_os_image_not_window_title(native):
    _, kernel, _ = native

    def wrong(_h, _f, buf, _s):
        buf.value = r"C:\Windows\System32\cmd.exe"
        return 1

    kernel.QueryFullProcessImageNameW.side_effect = wrong
    with pytest.raises(ValueError, match="not Notepad"):
        N.NotepadTarget(56)
    kernel.CloseHandle.assert_called_once()


@pytest.mark.parametrize("field,value", [("created", 456), ("pid", 57), ("editor", 601), ("image", "other")])
def test_process_reuse_or_target_replacement_is_denied(native, monkeypatch, field, value):
    target = N.NotepadTarget(56)
    monkeypatch.setattr(target, "_identity", lambda _: replace(target.bound, **{field: value}))
    with pytest.raises(ValueError, match="changed"):
        target.write("hello")
    native[2].assert_not_called()


@pytest.mark.parametrize("focus", [None, (601, 0)])
def test_unknown_or_different_editor_focus_has_no_output(native, monkeypatch, focus):
    target = N.NotepadTarget(56)
    monkeypatch.setattr(N, "focused_notepad", lambda _: focus)
    with pytest.raises(ValueError, match="focused"):
        target.write("hello")
    native[2].assert_not_called()


def test_foreground_change_has_no_output(native):
    target = N.NotepadTarget(56)
    native[0].GetForegroundWindow.return_value = 900
    with pytest.raises(ValueError, match="foreground"):
        target.write("hello")
    native[2].assert_not_called()


def test_text_is_delivered_only_to_bound_editor(native):
    target = N.NotepadTarget(56)
    executor = Executor(N.NotepadTextBackend(target), SessionClock(), live=True, command_check=target.check_command)
    result = asyncio.run(executor.execute(parse_line('type "hello"'), None))
    assert result.injected and not result.error
    args = native[2].call_args.args
    assert args[:3] == (600, 0x00C2, 1) and args[3].value == "hello"


@pytest.mark.parametrize(
    "line",
    [
        'open "Notepad"',
        'open "PowerShell"',
        'close "Notepad"',
        "press win+r",
        "press alt+tab",
        "press return",
        "press space",
        "click 1 1",
        "hold shift",
        "move 1 1",
        "release mouse",
    ],
)
def test_no_app_management_global_keys_or_pointer_actions(native, line):
    target = N.NotepadTarget(56)
    executor = Executor(N.NotepadTextBackend(target), SessionClock(), live=True, command_check=target.check_command)
    result = asyncio.run(executor.execute(parse_line(line), None))
    assert not result.injected and result.error and not result.events
    native[2].assert_not_called()


@pytest.mark.parametrize("text", ["a\nb", "a\rb", "a\tb", "a\x00b", "a\u2028b", "a\u2029b"])
def test_control_text_is_not_injected(native, text):
    target = N.NotepadTarget(56)
    with pytest.raises(ValueError, match="control characters"):
        target.write(text)
    native[2].assert_not_called()


@pytest.mark.parametrize("kind", ["key_down", "key_up", "mouse_down", "mouse_up", "mouse_move"])
def test_backend_itself_refuses_global_events(native, kind):
    with pytest.raises(ValueError, match="global input"):
        N.NotepadTextBackend(N.NotepadTarget(56)).post(OSEvent(kind))
    native[2].assert_not_called()


def test_focus_is_rechecked_between_chunks(native):
    target = N.NotepadTarget(56)
    executor = Executor(N.NotepadTextBackend(target), SessionClock(), live=True, command_check=target.check_command)
    native[2].side_effect = lambda *_: setattr(native[0].GetForegroundWindow, "return_value", 900)
    with pytest.raises(ValueError, match="foreground"):
        asyncio.run(executor.execute(parse_line('type "' + "a" * 41 + '"'), None))
    assert native[2].call_count == 1


def test_kill_switch_before_or_between_chunks_stops_output(native):
    target = N.NotepadTarget(56)
    kill = KillSwitch()
    executor = Executor(
        N.NotepadTextBackend(target), SessionClock(), kill, live=True, command_check=target.check_command
    )
    native[2].side_effect = lambda *_: kill.trigger("test stop")
    result = asyncio.run(executor.execute(parse_line('type "' + "a" * 41 + '"'), None))
    assert result.error == "stopped by kill switch" and native[2].call_count == 1
    native[2].reset_mock()
    result = asyncio.run(executor.execute(parse_line('type "hello"'), None))
    assert result.error == "stopped by kill switch"
    native[2].assert_not_called()


def test_release_all_does_not_depend_on_target_focus(native):
    target = N.NotepadTarget(56)
    native[0].GetForegroundWindow.return_value = 900
    executor = Executor(N.NotepadTextBackend(target), SessionClock(), live=True, command_check=target.check_command)
    assert not asyncio.run(executor.execute(parse_line("release all"), None)).error
    native[2].assert_not_called()


def test_focus_wait_is_bounded_and_killable(native):
    target = N.NotepadTarget(56)
    native[0].GetForegroundWindow.return_value = 900
    kill = KillSwitch()
    assert not asyncio.run(target.wait_for_focus(kill, timeout=0))
    kill.trigger("stop")
    assert not asyncio.run(target.wait_for_focus(kill))


def test_focus_wait_accepts_only_bound_target(native):
    assert asyncio.run(N.NotepadTarget(56).wait_for_focus(KillSwitch()))


@pytest.mark.parametrize("approved,focus_ok", [(True, True), (False, True), (True, False)])
def test_cli_wires_approval_and_scope_to_real_text_backend(native, monkeypatch, tmp_path, approved, focus_ok):
    from PIL import Image

    from openskydive import cli
    from openskydive.act import backend, interrupt
    from openskydive.capture import backends, displays
    from openskydive.providers.fake import FakeProvider
    from openskydive import providers
    from openskydive import safety
    from openskydive.types import DisplayGeometry

    monkeypatch.setattr(cli, "sys", NS(platform="win32", stdin=NS(isatty=lambda: True)))
    monkeypatch.setattr("builtins.input", lambda _: "live")
    cfg = cli.Config(provider="ollama:test", decider="local", data_dir=str(tmp_path), runs_dir=str(tmp_path))
    monkeypatch.setattr(cli, "load_config", lambda *_: cfg)
    monkeypatch.setattr(providers, "get_provider", lambda *_: FakeProvider(script='type "hello"\ndone "ok"\n'))
    monkeypatch.setattr(
        backends, "make_backend", lambda *_: NS(name="fixture", grab=lambda *_: Image.new("RGB", (30, 30)))
    )
    monkeypatch.setattr(displays, "pick_display", lambda _: DisplayGeometry(1, 0, 0, 30, 30, 1))
    monkeypatch.setattr(displays, "cursor_position", lambda: (0, 0))
    monkeypatch.setattr(backend, "make_input_backend", lambda *_: pytest.fail("must not construct global input"))
    monitor = NS(error=None, start=lambda: monitor, stop=lambda: None, idle_for=lambda: 10)
    monkeypatch.setattr(interrupt, "UserInputMonitor", lambda *_, **__: monitor)

    async def approval(*_):
        return approved

    async def focus(*_):
        return focus_ok

    approve = Mock(wraps=approval)
    monkeypatch.setattr(safety, "terminal_confirm", approve)
    monkeypatch.setattr(N.NotepadTarget, "wait_for_focus", focus)
    assert cli.main(["run", "--live", "--notepad-test-pid", "56", "--text", "insert test text"]) == 0
    assert native[2].called is (approved and focus_ok)
    approve.assert_called_once()
