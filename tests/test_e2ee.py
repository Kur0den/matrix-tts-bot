"""暗号鍵イベントのテスト。"""

from __future__ import annotations

import base64
from types import SimpleNamespace

import pytest

from ttbot import e2ee


def test_new_key_is_32_bytes_and_random():
    assert len(e2ee.new_key()) == 32
    assert e2ee.new_key() != e2ee.new_key()


def test_event_type_appends_call_id():
    assert e2ee.event_type("") == "m.call.encryption_keys"
    assert e2ee.event_type("CALL") == "m.call.encryption_keys.CALL"


def test_build_content_matches_element_shape():
    key = bytes(range(32))
    content = e2ee.build_content("!r:x", "@bot:example.org:DEV", "DEV", key)
    assert content["room_id"] == "!r:x"
    assert content["member_id"] == "@bot:example.org:DEV"
    assert content["member"] == {"claimed_device_id": "DEV",
                                 "id": "@bot:example.org:DEV"}
    # Element は media_key を読む。古い実装向けに keys も同じ物を入れる
    assert content["media_key"] == content["keys"]
    assert base64.b64decode(content["media_key"]["key"]) == key
    assert content["media_key"]["index"] == 0


def test_parse_element_shape():
    key = bytes(range(32))
    content = e2ee.build_content("!r:x", "@bot:example.org:DEV", "DEV", key, index=2)
    parsed = e2ee.parse_content(content)
    assert parsed["DEV"] == {"key": key, "index": 2}


def test_parse_old_list_shape():
    parsed = e2ee.parse_content({
        "device_id": "DEV",
        "keys": [{"key": "AAEC", "index": 1}],
    })
    assert parsed["DEV"] == {"key": b"\x00\x01\x02", "index": 1}


def test_parse_ignores_junk():
    assert e2ee.parse_content({}) == {}
    assert e2ee.parse_content({"device_id": "DEV"}) == {}
    assert e2ee.parse_content({"member": {}, "media_key": {"key": "AAEC"}}) == {}


class _FakeStore:
    def __init__(self, devices):
        self.devices = devices

    def active_user_devices(self, user_id):
        return self.devices.get(user_id, [])


class _FakeOlm:
    def __init__(self, devices):
        self.device_store = _FakeStore(devices)
        self.session_store = {"curve": object()}
        self.outgoing_to_device_messages: list = []
        self.encrypted: list[tuple] = []

    def _olm_encrypt(self, session, device, event_type, content):
        self.encrypted.append((device.device_id, event_type, content))
        return {"algorithm": "m.olm.v1.curve25519-aes-sha2", "ciphertext": {}}


class _FakeClient:
    def __init__(self, olm):
        self.olm = olm
        self.user_id = "@bot:example.org"
        self.device_id = "DEV"
        self.claimed: list = []
        self.flushed = 0

    def get_missing_sessions(self, room_id):
        return {"@u:example.org": ["UD"]}

    async def keys_claim(self, missing):
        self.claimed.append(missing)

    async def send_to_device_messages(self):
        self.flushed += 1


async def test_send_keys_encrypts_per_device_and_skips_self():
    peer = SimpleNamespace(user_id="@u:example.org", device_id="UD", curve25519="curve")
    me = SimpleNamespace(user_id="@bot:example.org", device_id="DEV", curve25519="mycurve")
    olm = _FakeOlm({"@u:example.org": [peer], "@bot:example.org": [me]})
    client = _FakeClient(olm)
    content = e2ee.build_content("!r:x", "@bot:example.org:DEV", "DEV", b"k" * 32)

    sent = await e2ee.send_keys(client, "!r:x", ["@u:example.org", "@bot:example.org"],
                                content)

    assert sent == 1
    assert client.claimed == [{"@u:example.org": ["UD"]}]      # 足りないセッションは claim
    assert client.flushed == 1
    message = olm.outgoing_to_device_messages[0]
    assert message.type == "m.room.encrypted"
    assert message.recipient == "@u:example.org"
    assert message.recipient_device == "UD"


async def test_send_keys_without_crypto_raises():
    client = SimpleNamespace(olm=None)
    with pytest.raises(e2ee.E2eeError):
        await e2ee.send_keys(client, "!r:x", ["@u:example.org"], {})
