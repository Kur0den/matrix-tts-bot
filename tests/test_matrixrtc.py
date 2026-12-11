"""call.member の組み立てのテスト。"""

from __future__ import annotations

import pytest

from ttbot import matrixrtc


def test_membership_identity_and_state_key():
    assert matrixrtc.membership_id("@bot:example.org", "DEV") == "@bot:example.org:DEV"
    # 標準は `_${user}_${device}_${application}${call_id}`（先頭 _ なので ruma 系でも通る）
    assert matrixrtc.member_state_key("@bot:example.org", "DEV") == \
        "_@bot:example.org_DEV_m.call"
    assert matrixrtc.member_state_key("@bot:example.org", "DEV", "user_device") == \
        "@bot:example.org_DEV"
    assert matrixrtc.member_state_key("@bot:example.org", "DEV", "user") == \
        "@bot:example.org"


def test_call_member_matches_element_session_schema():
    content = matrixrtc.build_call_member(
        user_id="@bot:example.org",
        device_id="DEV",
        session_id="sess",
        livekit_service_url="https://livekit.example.org",
        livekit_alias="!room:example.org",
    )
    assert content["m.call.intent"] == "audio"
    assert content["scope"] == "m.room"
    assert content["membershipID"] == "@bot:example.org:DEV"
    assert content["device_id"] == "DEV"
    # expires は絶対時刻ではなく created_ts からの相対ミリ秒
    assert content["expires"] == matrixrtc.MEMBER_TTL_MS
    # 初回参加では created_ts を書かない（サーバの origin_server_ts を使う）
    assert "created_ts" not in content
    # focus_active が無いと Element はメンバーを捨てる
    assert content["focus_active"] == {"type": "livekit", "focus_selection": "multi_sfu"}
    focus = content["foci_preferred"][0]
    assert focus["type"] == "livekit"
    assert focus["livekit_alias"] == "!room:example.org"
    assert "foci_active" not in content


def test_pick_focus_prefers_active_then_preferred():
    active = {"foci_active": [{"type": "livekit", "livekit_service_url": "https://a"}]}
    assert matrixrtc.pick_focus(active)["livekit_service_url"] == "https://a"
    preferred = {"foci_preferred": [{"type": "livekit", "livekit_service_url": "https://b"}]}
    assert matrixrtc.pick_focus(preferred)["livekit_service_url"] == "https://b"
    assert matrixrtc.pick_focus({"foci_active": [{"type": "other"}]}) is None


def test_call_member_membership_can_follow_sfu_identity():
    """SFU が決めた identity を membershipID にそのまま入れる。"""
    content = matrixrtc.build_call_member(
        user_id="@bot:example.org", device_id="DEV", session_id="s",
        livekit_service_url="https://lk", livekit_alias="!r:x",
        membership_override="@bot:example.org:",
    )
    assert content["membershipID"] == "@bot:example.org:"


class _FakeClient:
    def __init__(self, response):
        if not isinstance(response, list):
            response = [response]
        self.responses = response
        self.calls: list[dict] = []

    async def room_put_state(self, room_id, event_type, content, state_key=""):
        self.calls.append({"room_id": room_id, "type": event_type,
                           "content": content, "state_key": state_key})
        return self.responses[min(len(self.calls) - 1, len(self.responses) - 1)]


class RoomPutStateError(Exception):
    message = "not allowed"


class StateKeyError(Exception):
    message = "Auth check failed: sender cannot send event with `state_key` matching another user's ID"


async def test_put_member_writes_state_event_with_rtc_key():
    client = _FakeClient(object())
    content = matrixrtc.build_call_member(
        user_id="@bot:example.org", device_id="DEV", session_id="s",
        livekit_service_url="https://lk", livekit_alias="!r:example.org")
    style = await matrixrtc.put_member(client, "!r:example.org", content,
                                       "@bot:example.org", "DEV")
    call = client.calls[0]
    assert style == "rtc"
    assert call["type"] == matrixrtc.CALL_MEMBER_TYPE
    assert call["state_key"] == "_@bot:example.org_DEV_m.call"
    assert call["content"]["membershipID"] == "@bot:example.org:DEV"


async def test_put_member_falls_back_when_state_key_rejected():
    """state_key が拒まれたら user_device → user の順に落とす。"""
    client = _FakeClient([StateKeyError(), StateKeyError(), object()])
    style = await matrixrtc.put_member(client, "!r:example.org", {},
                                       "@bot:example.org", "DEV")
    assert style == "user"
    assert [c["state_key"] for c in client.calls] == [
        "_@bot:example.org_DEV_m.call", "@bot:example.org_DEV", "@bot:example.org",
    ]


async def test_put_member_does_not_retry_on_other_errors():
    client = _FakeClient(RoomPutStateError())
    with pytest.raises(RuntimeError, match="call.member"):
        await matrixrtc.put_member(client, "!r:example.org", {}, "@bot:example.org", "DEV")
    assert len(client.calls) == 1
