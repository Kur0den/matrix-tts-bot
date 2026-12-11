"""暗号鍵イベントのテスト。"""

from __future__ import annotations

import pytest

from ttbot import e2ee


def test_new_key_is_32_bytes_and_random():
    assert len(e2ee.new_key()) == 32
    assert e2ee.new_key() != e2ee.new_key()


def test_event_type_appends_call_id():
    assert e2ee.event_type("") == "m.call.encryption_keys"
    assert e2ee.event_type("CALL") == "m.call.encryption_keys.CALL"


def test_build_and_parse_roundtrip():
    key = bytes(range(32))
    content = e2ee.build_content("", "DEV", key)
    parsed = e2ee.parse_content(content)
    assert parsed["DEV"]["key"] == key
    assert parsed["DEV"]["index"] == 0


def test_parse_ignores_broken_entries():
    assert e2ee.parse_content({"device_id": "DEV", "keys": []}) == {}
    assert e2ee.parse_content({}) == {}
    parsed = e2ee.parse_content({"device_id": "DEV", "keys": [{"key": "AAEC", "index": 2}]})
    assert parsed["DEV"] == {"key": b"\x00\x01\x02", "index": 2}
