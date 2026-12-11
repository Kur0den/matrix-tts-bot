"""call.member の組み立てのテスト。"""

from __future__ import annotations

import pytest

from ttbot import matrixrtc


def test_membership_identity_and_state_key():
    assert matrixrtc.membership_id("@bot:example.org", "DEV") == "@bot:example.org:DEV"
    assert matrixrtc.member_state_key("@bot:example.org", "DEV") == "@bot:example.org_DEV"


def test_call_member_has_fields_element_needs():
    content = matrixrtc.build_call_member(
        user_id="@bot:example.org",
        device_id="DEV",
        session_id="sess",
        livekit_service_url="https://livekit.example.org",
        livekit_alias="!room:example.org",
        now_ms=1000,
    )
    assert content["m.call.intent"] == "video"
    assert content["scope"] == "m.room"
    assert content["membershipID"] == "@bot:example.org:DEV"
    assert content["device_id"] == "DEV"
    assert content["session_id"] == "sess"
    assert content["created_ts"] == 1000
    assert content["expires"] > 1000
    assert content["feeds"][0]["audioMuted"] is False
    focus = content["foci_active"][0]
    assert focus["type"] == "livekit"
    assert focus["livekit_alias"] == "!room:example.org"


def test_pick_focus_prefers_active_then_preferred():
    active = {"foci_active": [{"type": "livekit", "livekit_service_url": "https://a"}]}
    assert matrixrtc.pick_focus(active)["livekit_service_url"] == "https://a"
    preferred = {"foci_preferred": [{"type": "livekit", "livekit_service_url": "https://b"}]}
    assert matrixrtc.pick_focus(preferred)["livekit_service_url"] == "https://b"
    assert matrixrtc.pick_focus({"foci_active": [{"type": "other"}]}) is None


class _FakeClient:
    def __init__(self, response):
        self.response = response
        self.calls: list[dict] = []

    async def room_put_state(self, room_id, event_type, content, state_key=""):
        self.calls.append({"room_id": room_id, "type": event_type,
                           "content": content, "state_key": state_key})
        return self.response


class RoomPutStateError(Exception):
    message = "not allowed"


async def test_put_member_writes_state_event_with_device_key():
    client = _FakeClient(object())
    content = matrixrtc.build_call_member(
        user_id="@bot:example.org", device_id="DEV", session_id="s",
        livekit_service_url="https://lk", livekit_alias="!r:example.org")
    await matrixrtc.put_member(client, "!r:example.org", content, "@bot:example.org", "DEV")
    call = client.calls[0]
    assert call["type"] == matrixrtc.CALL_MEMBER_TYPE
    assert call["state_key"] == "@bot:example.org_DEV"
    assert call["content"]["membershipID"] == "@bot:example.org:DEV"


async def test_put_member_raises_on_error_response():
    client = _FakeClient(RoomPutStateError())
    with pytest.raises(RuntimeError, match="call.member"):
        await matrixrtc.put_member(client, "!r:example.org", {}, "@bot:example.org", "DEV")
