"""Untrusted commands must stay inert when run/replay renders a timing table."""

import json

import pytest

from openskydive.brain import timing_table
from openskydive.cli import main
from openskydive.clock import ActionTiming


UNTRUSTED = [
    ("\x1b[2J", r"\x1b[2J"),
    ("\rforged", r"\rforged"),
    ("\nforged", r"\nforged"),
    ("\tforged", r"\tforged"),
    ("\x08forged", r"\x08forged"),
    ("\u202eforged", r"\u202eforged"),
    ("\u200bforged", r"\u200bforged"),
]


@pytest.mark.parametrize("payload,visible", UNTRUSTED)
def test_timing_table_escapes_command_without_changing_record(payload, visible):
    timing = ActionTiming(1, 1, f'say "{payload}"', frame_t=0.0, dispatched_t=0.4)
    original = timing.to_dict()
    table = timing_table([timing])
    assert payload not in table and visible in table
    assert len(table.splitlines()) == 3  # Header, separator and one actual command.
    assert "400" in table and timing.to_dict() == original


@pytest.mark.parametrize("payload,visible", UNTRUSTED)
def test_replay_prints_inert_timing_command(tmp_path, capsys, payload, visible):
    timing = ActionTiming(1, 1, f'say "{payload}"', frame_t=0.0, dispatched_t=0.4)
    path = tmp_path / "timing.jsonl"
    record = {"type": "timing", "t": 0.4, **timing.to_dict()}
    log = json.dumps(record) + "\n"
    path.write_text(log, encoding="utf-8")
    assert main(["replay", str(path)]) == 0
    output = capsys.readouterr().out
    assert payload not in output and visible in output and "400" in output
    assert path.read_text(encoding="utf-8") == log


def test_timing_table_distinguishes_literal_escape_from_format_character():
    actual = timing_table([ActionTiming(1, 1, 'say "\u202e"')])
    literal = timing_table([ActionTiming(1, 1, r'say "\u202e"')])
    assert actual != literal
    assert r"\u202e" in actual and r"\\u202e" in literal


def test_escaped_command_is_clipped_to_column_without_breaking_table():
    table = timing_table([ActionTiming(1, 1, "\x1b" * 40)])
    header, separator, row = table.splitlines()
    assert "\x1b" not in table and r"\x1b" in row and "..." in row
    assert len(row) == len(separator) == len(header)


def test_timing_table_preserves_printable_text_and_multiline_layout():
    command = 'type "æøå 😀"'
    table = timing_table([ActionTiming(1, 1, command), ActionTiming(1, 2, 'done "ok"')])
    assert command in table and 'done "ok"' in table
    assert len(table.splitlines()) == 4
