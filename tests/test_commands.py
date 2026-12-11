"""コマンド解釈のテスト。"""

from __future__ import annotations

import pytest

from ttbot import commands


def test_parse_join():
    cmd = commands.parse("!tts join")
    assert cmd is not None
    assert cmd.name == "join"
    assert cmd.args == ()


def test_parse_is_case_insensitive_and_keeps_args():
    cmd = commands.parse("!tts VOICE zundamon")
    assert cmd is not None
    assert cmd.name == "voice"
    assert cmd.args == ("zundamon",)


def test_non_command_returns_none():
    assert commands.parse("ただのメッセージ") is None


def test_unknown_command_raises():
    with pytest.raises(commands.CommandError):
        commands.parse("!tts うたう")


def test_bare_prefix_is_help():
    cmd = commands.parse("!tts")
    assert cmd is not None and cmd.name == "help"


def test_parse_assignments_mixes_values():
    params = commands.parse_assignments(("speed=1.2", "volume=0.8"))
    assert params == {"speed": 1.2, "volume": 0.8}


def test_parse_assignments_rejects_range_and_syntax():
    with pytest.raises(commands.CommandError):
        commands.parse_assignments(("speed=9",))
    with pytest.raises(commands.CommandError):
        commands.parse_assignments(("speed",))
    with pytest.raises(commands.CommandError):
        commands.parse_assignments(("naisu=1",))


def test_parse_speaker_accepts_id_and_name():
    assert commands.parse_speaker("3") == 3
    assert commands.parse_speaker("ずんだもん") == "ずんだもん"
    with pytest.raises(commands.CommandError):
        commands.parse_speaker("  ")


def test_help_lists_every_command_except_help_itself():
    body = commands.help_text("!tts")
    for name in commands.HELP_ITEMS:
        if name == "help":
            continue
        assert name in body
    assert "!tts join" in body
    assert body.count("\n") >= len(commands.HELP_ITEMS) - 2


def test_help_topic_returns_usage_and_description():
    body = commands.help_text("!tts", "voice")
    assert body.startswith("!tts voice <話者ID|名前>")
    assert "自分の声を変える" in body
    assert commands.help_text("!bot", "join").startswith("!bot join")


def test_help_unknown_topic_raises():
    with pytest.raises(commands.CommandError):
        commands.help_text("!tts", "うたう")
