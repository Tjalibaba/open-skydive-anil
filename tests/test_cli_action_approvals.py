import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from openskydive import cli, config
from openskydive.commands import parse_line
from openskydive.safety import gate


def test_flag_and_trusted_config_enable_every_action(monkeypatch, tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("confirm_every_action = true\n")
    assert cli._config_from_args(NS(config=str(path))).confirm_every_action
    assert cli._config_from_args(NS(config=str(path), confirm_every_action=True)).confirm_every_action
    path.write_text('confirm_every_action = "false"\n')
    with pytest.raises(ValueError, match="confirm_every_action"):
        config.load_config(path)


def test_cwd_config_cannot_weaken_every_action(monkeypatch, tmp_path):
    user = tmp_path / "user.toml"
    user.write_text("confirm_every_action = true\n")
    cwd = tmp_path / "openskydive.toml"
    cwd.write_text("confirm_every_action = false\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "CONFIG_PATHS", [user, config.CWD_CONFIG])
    assert config.load_config().confirm_every_action


def test_cli_flag_reaches_runtime_config(monkeypatch, tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("provider = 'fake:demo'\n")
    run = AsyncMock(return_value=0)
    monkeypatch.setattr(cli, "_run_async", run)
    assert cli.main(["run", "--config", str(path), "--confirm-every-action", "--text", "preview"]) == 0
    assert run.call_args.args[1].confirm_every_action


def test_session_cannot_disable_trusted_every_action(monkeypatch):
    from test_server import client

    monkeypatch.setattr("test_server.Config", lambda **kw: config.Config(**kw, confirm_every_action=True))

    async def scenario():
        async with client(confirm_every_action=False, confirmations=False) as (_, session):
            assert session.confirm_every_action and session.confirmations

    asyncio.run(scenario())


@pytest.fixture
def windows_cli(monkeypatch):
    cfg = config.Config(provider="ollama:test", confirmations=False)
    monkeypatch.setattr(cli, "sys", NS(platform="win32", stdin=NS(isatty=lambda: True)))
    monkeypatch.setattr(cli, "load_config", lambda *_: cfg)
    run = AsyncMock(return_value=0)
    monkeypatch.setattr(cli, "_run_async", run)
    return cfg, run


@pytest.mark.parametrize("flags", [[], ["--yes-live"], ["--no-confirm"], ["--no-tap"], ["--notepad-test-pid", "0"]])
def test_windows_live_missing_scope_or_weakening_flags_are_rejected(windows_cli, flags):
    _, run = windows_cli
    assert cli.main(["run", "--live", *flags]) == 2
    run.assert_not_called()


def test_windows_startup_approval_forces_action_approvals(windows_cli, monkeypatch):
    cfg, run = windows_cli
    approve = Mock(return_value="live")
    monkeypatch.setattr("builtins.input", approve)
    assert cli.main(["run", "--live", "--notepad-test-pid", "56"]) == 0
    approve.assert_called_once()
    assert cfg.confirmations and cfg.confirm_every_action
    assert run.call_args.args[0].notepad_test_pid == 56


@pytest.mark.parametrize("answer", ["no", "", "yes"])
def test_startup_without_exact_live_approval_has_no_effect(windows_cli, monkeypatch, answer):
    monkeypatch.setattr("builtins.input", lambda *_: answer)
    assert cli.main(["run", "--live", "--notepad-test-pid", "56"]) == 2
    windows_cli[1].assert_not_called()


def test_noninteractive_startup_refuses(windows_cli, monkeypatch):
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    assert cli.main(["run", "--live", "--notepad-test-pid", "56"]) == 2
    windows_cli[1].assert_not_called()


def test_fake_provider_still_cannot_start_live(windows_cli):
    windows_cli[0].provider = "fake:demo"
    assert cli.main(["run", "--live", "--notepad-test-pid", "56"]) == 2
    windows_cli[1].assert_not_called()


def test_missing_console_refuses_action(monkeypatch):
    monkeypatch.setattr(gate, "sys", NS(stdin=NS(isatty=lambda: False)))
    assert not asyncio.run(gate.terminal_confirm(parse_line('type "hello"'), gate.Verdict("confirm")))


@pytest.mark.parametrize("key,expected", [("y", True), ("Y", True), ("n", False), ("\r", False), ("\x1b", False)])
def test_windows_console_approval_has_no_input_thread(monkeypatch, key, expected):
    # Two empty buffer checks, then a fresh key after the prompt.
    hit = iter([False, False, True])
    monkeypatch.setitem(sys.modules, "msvcrt", NS(kbhit=lambda: next(hit), getwch=lambda: key))
    monkeypatch.setattr(gate, "sys", NS(platform="win32", stdin=NS(isatty=lambda: True)))
    assert asyncio.run(gate.terminal_confirm(parse_line('type "hello"'), gate.Verdict("confirm"))) is expected


def test_windows_console_timeout_refuses_without_background_reader(monkeypatch):
    monkeypatch.setitem(sys.modules, "msvcrt", NS(kbhit=lambda: False, getwch=lambda: pytest.fail("no key")))
    monkeypatch.setattr(gate, "sys", NS(platform="win32", stdin=NS(isatty=lambda: True)))
    ticks = iter([0, 61])
    monkeypatch.setattr(gate, "time", NS(monotonic=lambda: next(ticks)))
    assert not asyncio.run(gate.terminal_confirm(parse_line('type "hello"'), gate.Verdict("confirm")))


def test_stop_cancels_confirmation_and_late_y_cannot_approve_next_request(monkeypatch):
    from openskydive.safety.killswitch import KillSwitch

    keys = []
    monkeypatch.setitem(sys.modules, "msvcrt", NS(kbhit=lambda: bool(keys), getwch=lambda: keys.pop(0)))
    monkeypatch.setattr(gate, "sys", NS(platform="win32", stdin=NS(isatty=lambda: True)))
    kill = KillSwitch()
    cmd, verdict = parse_line('type "hello"'), gate.Verdict("confirm")

    async def scenario():
        pending = asyncio.create_task(gate.terminal_confirm(cmd, verdict, stopped=lambda: kill.stopped))
        await asyncio.sleep(0)  # Prompt is now polling with another window focused.
        kill.on_escape(1.0)
        kill.on_escape(1.2)
        keys.append("y")
        assert not await asyncio.wait_for(pending, 0.25)
        assert keys == ["y"]
        next_prompt = asyncio.create_task(gate.terminal_confirm(cmd, verdict))
        await asyncio.sleep(0)
        assert keys == [] and not next_prompt.done()  # Old Y was drained, not reused.
        next_prompt.cancel()
        with pytest.raises(asyncio.CancelledError):
            await next_prompt

    asyncio.run(scenario())


def test_persistent_console_buffer_and_read_error_fail_closed(monkeypatch):
    monkeypatch.setattr(gate, "sys", NS(platform="win32", stdin=NS(isatty=lambda: True)))
    console = NS(kbhit=lambda: True, getwch=Mock(return_value="y"))
    monkeypatch.setitem(sys.modules, "msvcrt", console)
    cmd, verdict = parse_line('type "hello"'), gate.Verdict("confirm")
    assert not asyncio.run(gate.terminal_confirm(cmd, verdict))
    assert console.getwch.call_count == 256
    console.getwch.side_effect = OSError("console detached")
    assert not asyncio.run(gate.terminal_confirm(cmd, verdict))


def test_confirmation_escapes_invisible_and_terminal_controls_before_approval(monkeypatch, capsys):
    hit = iter([False, False, True])
    monkeypatch.setitem(sys.modules, "msvcrt", NS(kbhit=lambda: next(hit), getwch=lambda: "n"))
    monkeypatch.setattr(gate, "sys", NS(platform="win32", stdin=NS(isatty=lambda: True)))
    assert not asyncio.run(
        gate.terminal_confirm(parse_line('type "a\u202e\u200b\\\\u202e"'), gate.Verdict("confirm", "\x1b[2J"))
    )
    shown = capsys.readouterr().out
    assert "\u202e" not in shown and "\u200b" not in shown and "\x1b" not in shown
    assert r"\u202e" in shown and r"\u200b" in shown and r"\x1b[2J" in shown


def test_printer_also_escapes_model_output_before_confirmation():
    from io import StringIO

    from openskydive.brain.loop import Printer
    from openskydive.clock import SessionClock
    from openskydive.commands import terminal_text

    sink = StringIO()
    printer = Printer(SessionClock(), sink)
    printer("cmd: \u202e\x1b[2J\rforged prompt")
    printer.raw("\u200b")
    assert "\u202e" not in sink.getvalue() and "\x1b" not in sink.getvalue() and "\r" not in sink.getvalue()
    assert r"\u202e" in sink.getvalue() and r"\u200b" in sink.getvalue()
    assert terminal_text("æøå 😀") == "æøå 😀"
    assert terminal_text(r"\u202e") != terminal_text("\u202e")


@pytest.mark.parametrize("approved", [False, True])
def test_every_action_controls_actual_executor_output(approved):
    from test_brain import make

    brain, _, backend, _ = make('type "hello"\ndone "ok"\n')
    brain.gate.live = True
    brain.gate.confirm_every_action = True
    brain.gate.confirmations = False
    brain.gate.confirm = AsyncMock(return_value=approved)
    asyncio.run(brain.run("type test text"))
    assert bool(backend.posted) is approved
    brain.gate.confirm.assert_awaited_once()


def test_voice_script_default_is_offline_and_live_is_explicit():
    text = (Path(__file__).parents[1] / "scripts/voice-control.ps1").read_text()
    preview = text.split("if (-not $Live) {", 1)[1].split("} else {", 1)[0]
    assert "--dry-run --provider fake:demo" in preview and "--voice" not in preview
    assert "snapshot_download" not in preview
    assert "--yes-live" not in text and "--no-confirm" not in text
    assert "--confirm-every-action --notepad-test-pid $NotepadProcessId" in text
