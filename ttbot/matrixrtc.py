"""MatrixRTC の call.member イベントを扱う。"""

from __future__ import annotations

import time
from typing import Any

CALL_MEMBER_TYPE = "org.matrix.msc3401.call.member"
MEMBER_TTL_MS = 4 * 60 * 60 * 1000


def membership_id(user_id: str, device_id: str) -> str:
    """LiveKit の identity と突き合わせるための識別子。"""
    return f"{user_id}:{device_id}"


# MatrixRTC の state key は `_${user_id}_${device_id}_${application}${call_id}`。
# 先頭が `_` なので、`@` 始まりを拒む ruma 系サーバでも通る。
STATE_KEY_STYLES = ("rtc", "user_device", "user")


def member_state_key(user_id: str, device_id: str,
                     style: str = "rtc", call_id: str = "") -> str:
    if style == "user":
        return user_id
    if style == "user_device":
        return f"{user_id}_{device_id}"
    return f"_{user_id}_{device_id}_m.call{call_id}"


def build_call_member(
    *,
    user_id: str,
    device_id: str,
    session_id: str,
    livekit_service_url: str,
    livekit_alias: str,
    call_id: str = "",
    expires_ms: int = MEMBER_TTL_MS,
    created_ts: int | None = None,
    membership_override: str | None = None,
) -> dict[str, Any]:
    """matrix-js-sdk の makeMyMembership と同じ形の call.member content。

    - `expires` は created_ts からの**相対ミリ秒**（絶対時刻ではない）
    - `focus_active` は必須。無いと Element はこのメンバーを捨てる
    - 古い実装は `foci_preferred` だけを読むので、そこに SFU を入れる
    """
    content: dict[str, Any] = {
        "application": "m.call",
        "call_id": call_id,
        "scope": "m.room",
        "m.call.intent": "audio",
        "device_id": device_id,
        "membershipID": membership_override or membership_id(user_id, device_id),
        "session_id": session_id,
        "expires": expires_ms,
        "focus_active": {"type": "livekit", "focus_selection": "multi_sfu"},
        "foci_preferred": [
            {
                "type": "livekit",
                "livekit_service_url": livekit_service_url,
                "livekit_alias": livekit_alias,
            }
        ],
    }
    if created_ts is not None:
        content["created_ts"] = created_ts
    return content


def pick_focus(content: dict[str, Any]) -> dict[str, Any] | None:
    """member content から livekit の focus を1つ選ぶ。"""
    for key in ("foci_active", "foci_preferred"):
        for focus in content.get(key) or []:
            if focus.get("type") == "livekit" and focus.get("livekit_service_url"):
                return focus
    return None


async def put_member(client, room_id: str, content: dict[str, Any],
                     user_id: str, device_id: str,
                     style: str = "rtc", call_id: str = "") -> str:
    """call.member を書く。通った state_key の流儀を返す。

    標準の `_user_device_m.call` から始めて、サーバに拒まれたら
    `user_device` → `user` の順に落とす（古い実装や ruma 系のため）。
    """
    order = [style] + [s for s in STATE_KEY_STYLES if s != style]
    last: Any = None
    for candidate in order:
        resp = await client.room_put_state(
            room_id,
            CALL_MEMBER_TYPE,
            content,
            state_key=member_state_key(user_id, device_id, candidate, call_id),
        )
        if not type(resp).__name__.endswith("Error"):
            return candidate
        last = resp
        if not _is_state_key_rejection(resp):
            break
    _check(last, "call.member を書く")
    return style


async def remove_member(client, room_id: str, user_id: str, device_id: str,
                        style: str = "rtc", call_id: str = "") -> None:
    resp = await client.room_put_state(
        room_id,
        CALL_MEMBER_TYPE,
        {},
        state_key=member_state_key(user_id, device_id, style, call_id),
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
