"""MatrixRTC の call.member イベントを扱う。"""

from __future__ import annotations

import time
from typing import Any

CALL_MEMBER_TYPE = "org.matrix.msc3401.call.member"
MEMBER_TTL_MS = 4 * 60 * 60 * 1000


def membership_id(user_id: str, device_id: str) -> str:
    """LiveKit の identity と突き合わせるための識別子。"""
    return f"{user_id}:{device_id}"


# MSC3757 非対応のサーバ（ruma 系）では `@` で始まる state_key は user_id と完全一致が必要。
STATE_KEY_STYLES = ("user_device", "user")


def member_state_key(user_id: str, device_id: str,
                     style: str = "user_device") -> str:
    if style == "user":
        return user_id
    return f"{user_id}_{device_id}"


def build_call_member(
    *,
    user_id: str,
    device_id: str,
    session_id: str,
    livekit_service_url: str,
    livekit_alias: str,
    call_id: str = "",
    now_ms: int | None = None,
    membership_override: str | None = None,
) -> dict[str, Any]:
    """Element Call が認識する形の call.member content を組み立てる。

    membership_override は、SFU が決めた LiveKit identity をそのまま入れるため。
    Element はこの ID で LiveKit の参加者と突き合わせるので、ずれると表示されない。
    """
    now = int(time.time() * 1000) if now_ms is None else now_ms
    focus = {
        "type": "livekit",
        "livekit_service_url": livekit_service_url,
        "livekit_alias": livekit_alias,
    }
    return {
        "application": "m.call",
        "call_id": call_id,
        "scope": "m.room",
        "m.call.intent": "video",
        "device_id": device_id,
        "membershipID": membership_override or membership_id(user_id, device_id),
        "session_id": session_id,
        "created_ts": now,
        "expires": now + MEMBER_TTL_MS,
        # 旧実装（Element の Session 形式）は foci_preferred しか見ないので両方書く
        "foci_active": [dict(focus)],
        "foci_preferred": [dict(focus)],
        "feeds": [
            {"purpose": "m.usermedia", "audioMuted": False, "videoMuted": False}
        ],
    }


def pick_focus(content: dict[str, Any]) -> dict[str, Any] | None:
    """member content から livekit の focus を1つ選ぶ。"""
    for key in ("foci_active", "foci_preferred"):
        for focus in content.get(key) or []:
            if focus.get("type") == "livekit" and focus.get("livekit_service_url"):
                return focus
    return None


async def put_member(client, room_id: str, content: dict[str, Any],
                     user_id: str, device_id: str,
                     style: str = "user_device") -> str:
    """call.member を書く。通った state_key の流儀を返す。

    サーバが MSC3757 未対応だと `@user:server_DEVICE` は 403 になるので、
    そのときは user_id そのものを state_key にして書き直す。
    """
    resp = await client.room_put_state(
        room_id,
        CALL_MEMBER_TYPE,
        content,
        state_key=member_state_key(user_id, device_id, style),
    )
    if style == "user_device" and _is_state_key_rejection(resp):
        retry = await client.room_put_state(
            room_id,
            CALL_MEMBER_TYPE,
            content,
            state_key=member_state_key(user_id, device_id, "user"),
        )
        _check(retry, "call.member を書く")
        return "user"
    _check(resp, "call.member を書く")
    return style


async def remove_member(client, room_id: str, user_id: str, device_id: str,
                        style: str = "user_device") -> None:
    resp = await client.room_put_state(
        room_id,
        CALL_MEMBER_TYPE,
        {},
        state_key=member_state_key(user_id, device_id, style),
    )
    _check(resp, "call.member を消す")


def _is_state_key_rejection(resp: Any) -> bool:
    message = str(getattr(resp, "message", resp))
    return "state_key" in message or "state key" in message


def _check(resp: Any, what: str) -> None:
    """nio はエラーを例外にせず返すので、ここで気づくようにする。"""
    if type(resp).__name__.endswith("Error"):
        raise RuntimeError(f"{what}のに失敗: {getattr(resp, 'message', resp)}")



async def read_members(client, room_id: str) -> list[dict[str, Any]]:
    try:
        resp = await client.room_get_state(room_id)
    except Exception:  # pragma: no cover - ネットワーク失敗は呼び出し側で扱う
        return []
    out: list[dict[str, Any]] = []
    for event in getattr(resp, "events", []) or []:
        if getattr(event, "type", "") == CALL_MEMBER_TYPE and getattr(event, "content", None):
            out.append(event.content)
    return out
