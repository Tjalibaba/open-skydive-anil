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
    state = NS(text="", start=0, end=0)

    def deliver(_editor, message, param=0, data=None):
        if message == 0x000E:
            return N.utf16_units(state.text)
        if message == 0x000D:
            data.value = state.text
            return N.utf16_units(state.text)
        if message == 0x00B0:
            param._obj.value, data._obj.value = state.start, state.end
            return 0
        assert message == 0x00C2
        raw = state.text.encode("utf-16-le")
        state.text = (raw[: state.start * 2] + param_bytes(data.value) + raw[state.end * 2 :]).decode("utf-16-le")
        state.start += N.utf16_units(data.value)
        state.end = state.start
        return 0

    write = Mock(side_effect=deliver)
    write.document = state
    write.deliver = deliver
    monkeypatch.setattr(N, "_editor_message", write)
    return user, kernel, write


def param_bytes(text):
    return text.encode("utf-16-le")


def insertions(native):
    return [call.args for call in native[2].call_args_list if call.args[1] == 0x00C2]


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


@pytest.mark.parametrize("api", ["OpenProcess", "QueryFullProcessImageNameW", "GetProcessTimes"])
def test_native_identity_failure_refuses_and_closes_open_handle(native, api):
    function = getattr(native[1], api)
    function.side_effect = None
    function.return_value = 0
    with pytest.raises(ValueError):
        N.NotepadTarget(56)
    assert native[1].CloseHandle.call_count == (api != "OpenProcess")
    assert not insertions(native)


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
    args = insertions(native)[0]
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


@pytest.mark.parametrize("text", ["a\nb", "a\rb", "a\tb", "a\x00b", "a\u2028b", "a\u2029b", "a\u202eb", "a\u200bb"])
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

    def lose_focus(*args):
        result = native[2].deliver(*args)
        if args[1] == 0x00C2:
            native[0].GetForegroundWindow.return_value = 900
        return result

    native[2].side_effect = lose_focus
    result = asyncio.run(executor.execute(parse_line('type "' + "a" * 41 + '"'), None))
    assert result.error and "foreground" in result.error and not result.injected
    assert len(insertions(native)) == 1


def test_kill_switch_before_or_between_chunks_stops_output(native):
    target = N.NotepadTarget(56)
    kill = KillSwitch()
    executor = Executor(
        N.NotepadTextBackend(target), SessionClock(), kill, live=True, command_check=target.check_command
    )

    def stop_after_write(*args):
        result = native[2].deliver(*args)
        if args[1] == 0x00C2:
            kill.trigger("test stop")
        return result

    native[2].side_effect = stop_after_write
    result = asyncio.run(executor.execute(parse_line('type "' + "a" * 41 + '"'), None))
    assert result.error == "stopped by kill switch" and len(insertions(native)) == 1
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


def test_readback_verifies_multiple_chunks_and_unicode_selection(native):
    target = N.NotepadTarget(56)
    text = "hello 😀 æøå " * 5
    executor = Executor(N.NotepadTextBackend(target), SessionClock(), live=True, command_check=target.check_command)
    result = asyncio.run(executor.execute(parse_line('type "' + text + '"'), None))
    assert result.injected and not result.error
    assert target.expected == native[2].document.text == text
    assert len(insertions(native)) > 1


@pytest.mark.parametrize("mode", ["noop", "partial", "wrong_same_length", "timeout_after_write"])
def test_unverified_effect_stops_session_and_never_retries(native, mode):
    target = N.NotepadTarget(56)
    kill = KillSwitch()
    target.stop = kill.trigger

    def faulty(*args):
        if args[1] != 0x00C2:
            return native[2].deliver(*args)
        if mode == "noop":
            return 0
        if mode in {"partial", "wrong_same_length"}:
            text = args[3].value[:2] if mode == "partial" else "X" * len(args[3].value)
            return native[2].deliver(*args[:3], N.ctypes.c_wchar_p(text))
        native[2].deliver(*args)
        raise OSError("acknowledgement timed out")

    native[2].side_effect = faulty
    executor = Executor(
        N.NotepadTextBackend(target), SessionClock(), kill, live=True, command_check=target.check_command
    )
    cmd = parse_line('type "' + "a" * 41 + '"')
    result = asyncio.run(executor.execute(cmd, None))
    assert result.error and not result.injected and kill.stopped and target.failed
    assert len(insertions(native)) == 1
    again = asyncio.run(executor.execute(cmd, None))
    assert again.error and not again.injected and len(insertions(native)) == 1


@pytest.mark.parametrize("change", ["text", "selection", "oversize"])
def test_user_edit_selection_or_oversize_is_not_overwritten(native, change):
    target = N.NotepadTarget(56)
    state = native[2].document
    if change == "text":
        state.text = "user text"
    elif change == "selection":
        state.start = state.end = 1
    else:
        state.text = "a" * (N.MAX_DOCUMENT_UNITS + 1)
    with pytest.raises(ValueError):
        target.write("hello")
    assert not insertions(native) and target.failed


def test_document_cap_applies_before_message_delivery(native, monkeypatch):
    monkeypatch.setattr(N, "MAX_DOCUMENT_UNITS", 3)
    with pytest.raises(ValueError, match="limit"):
        N.NotepadTarget(56).write("four")
    assert not insertions(native)


def test_dead_monitor_blocks_guarded_executor_before_any_message(native):
    from openskydive.act.interrupt import UserInputMonitor

    kill = KillSwitch()
    monitor = UserInputMonitor(kill)
    monitor._thread = NS(is_alive=lambda: False)
    target = N.NotepadTarget(56)
    target.health_check = monitor.require_healthy
    executor = Executor(
        N.NotepadTextBackend(target), SessionClock(), kill, live=True, command_check=target.check_command
    )
    result = asyncio.run(executor.execute(parse_line('type "hello"'), None))
    assert result.error and not result.injected and kill.stopped
    native[2].assert_not_called()


def test_monitor_loss_during_chunk_stops_verification_and_later_chunks(native):
    from openskydive.act.interrupt import UserInputMonitor

    kill = KillSwitch()
    alive = [True]
    monitor = UserInputMonitor(kill)
    monitor._thread = NS(is_alive=lambda: alive[0])
    target = N.NotepadTarget(56)
    target.health_check = monitor.require_healthy
    target.stop = kill.trigger

    def lose_hook(*args):
        result = native[2].deliver(*args)
        if args[1] == 0x00C2:
            alive[0] = False
        return result

    native[2].side_effect = lose_hook
    executor = Executor(
        N.NotepadTextBackend(target), SessionClock(), kill, live=True, command_check=target.check_command
    )
    result = asyncio.run(executor.execute(parse_line('type "' + "a" * 41 + '"'), None))
    assert kill.stopped and result.error and not result.injected and len(insertions(native)) == 1


@pytest.mark.parametrize(
    "approved,focus_ok,monitor_ok", [(True, True, True), (False, True, True), (True, False, True), (True, True, False)]
)
def test_cli_wires_approval_and_scope_to_real_text_backend(
    native, monkeypatch, tmp_path, approved, focus_ok, monitor_ok
):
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

    def healthy():
        if not monitor_ok:
            monitor.error = "monitor exited"
            raise ValueError(monitor.error)

    monitor = NS(error=None, start=lambda: monitor, stop=lambda: None, idle_for=lambda: 10, require_healthy=healthy)
    monkeypatch.setattr(interrupt, "UserInputMonitor", lambda *_, **__: monitor)

    async def approval(*_, **kwargs):
        assert not kwargs["stopped"]()
        return approved

    async def focus(*_):
        return focus_ok

    approve = Mock(wraps=approval)
    monkeypatch.setattr(safety, "terminal_confirm", approve)
    monkeypatch.setattr(N.NotepadTarget, "wait_for_focus", focus)
    assert cli.main(["run", "--live", "--notepad-test-pid", "56", "--text", "insert test text"]) == (
        0 if monitor_ok else 2
    )
    assert bool(insertions(native)) is (approved and focus_ok and monitor_ok)
    assert approve.call_count == int(monitor_ok)
