"""MatrixRTC の per-participant 鍵（自分の音声を復号してもらう方向）。

Element は to-device が**暗号化されていない**鍵イベントを捨てるので、
vodozemac（matrix-nio[e2e]）で 1 デバイスずつ Olm 暗号化して送る。
"""

from __future__ import annotations

import base64
import os
from typing import Any, Iterable

EVENT_PREFIX = "m.call.encryption_keys"
OLM_EVENT_TYPE = "m.room.encrypted"


class E2eeError(RuntimeError):
    pass


def new_key(size: int = 32) -> bytes:
    return os.urandom(size)


def event_type(call_id: str) -> str:
    return f"{EVENT_PREFIX}.{call_id}" if call_id else EVENT_PREFIX


def build_content(room_id: str, membership: str, device_id: str, key: bytes,
                  index: int = 0) -> dict[str, Any]:
    """Element Call が読む形（旧 `keys` も併記して両対応）。"""
    media_key = {"index": index, "key": base64.b64encode(key).decode()}
    return {
        "room_id": room_id,
        "member_id": membership,
        "media_key": media_key,
        "keys": media_key,
        "member": {"claimed_device_id": device_id, "id": membership},
    }


def parse_content(content: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """``{device_id: {"key": bytes, "index": int}}`` に読み直す。

    Element の形（member.claimed_device_id + media_key）と、
    えるの古い形（device_id + keys の配列）の両方を受ける。
    """
    device_id = (content.get("member") or {}).get("claimed_device_id") \
        or content.get("device_id")
    if not device_id:
        return {}
    media = content.get("media_key") or content.get("keys")
    if not media:
        return {}
    items: Iterable[Any] = media if isinstance(media, list) else [media]
    out: dict[str, dict[str, Any]] = {}
    for item in items:
        raw = item.get("key") if isinstance(item, dict) else None
        if not raw:
            continue
        try:
            key = base64.b64decode(raw)
        except (ValueError, TypeError) as exc:
            raise E2eeError(f"鍵の base64 が読めない: {raw!r}") from exc
        out[str(device_id)] = {"key": key, "index": int(item.get("index", 0))}
    return out


async def send_keys(client, room_id: str, user_ids: Iterable[str],
                    content: dict[str, Any]) -> int:
    """メンバーの各デバイスへ Olm で暗号化して鍵を配る。送ったデバイス数を返す。"""
    olm = getattr(client, "olm", None)
    if olm is None:
        raise E2eeError("E2EE が有効になっていない（matrix-nio[e2e] と load_store が要る）")

    targets = list(user_ids)
    missing = _missing_sessions(client, room_id)
    if missing:
        await client.keys_claim(missing)

    sent = 0
    for user_id in targets:
        for device in olm.device_store.active_user_devices(user_id):
            if user_id == client.user_id and device.device_id == client.device_id:
                continue
            session = olm.session_store.get(device.curve25519)
            if session is None:
                continue
            payload = olm._olm_encrypt(session, device, EVENT_PREFIX, content)
            olm.outgoing_to_device_messages.append(
                _to_device_message(OLM_EVENT_TYPE, user_id, device.device_id, payload)
            )
            sent += 1

    if sent:
        await client.send_to_device_messages()
    return sent


def _missing_sessions(client, room_id: str) -> dict[str, list[str]]:
    try:
        return client.get_missing_sessions(room_id) or {}
    except Exception:  # pragma: no cover - room がまだ client.rooms に無い等
        return {}


def _to_device_message(event_type: str, user_id: str, device_id: str,
                       content: dict[str, Any]):
    import nio

    return nio.ToDeviceMessage(event_type, user_id, device_id, content)
