"""本文の整形と読み上げ判定のテスト。"""

from __future__ import annotations

from ttbot import text


def test_clean_drops_code_and_urls():
    body = "見て ```py\nprint(1)\n``` これ https://example.com <@a:b>"
    cleaned = text.clean(body, 200)
    assert "print" not in cleaned
    assert "https" not in cleaned
    assert "<@a:b>" not in cleaned
    assert "見て" in cleaned


def test_clean_truncates_with_ellipsis():
    cleaned = text.clean("あ" * 50, 10)
    assert len(cleaned) == 11
    assert cleaned.endswith("…")


def test_should_read_skips_own_and_commands_and_empty():
    base = dict(own_user_id="@bot:x", prefix="!tts", sender="@me:x")
    assert text.should_read("こんにちは", **base) is True
    assert text.should_read("こんにちは", **{**base, "sender": "@bot:x"}) is False
    assert text.should_read("!tts join", **base) is False
    assert text.should_read("https://example.com", **base) is False
    assert text.should_read("x", **{**base, "msgtype": "m.image"}) is False
