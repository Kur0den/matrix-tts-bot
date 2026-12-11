"""MatrixRTC の per-participant 鍵（自分の音声を復号してもらう方向）。"""

from __future__ import annotations

import base64
import os
import uuid
from typing import Any, Iterable

import httpx

EVENT_PREFIX = "m.call.encryption_keys"


class E2eeError(RuntimeError):
    pass


def new_key(size: int = 32) -> bytes:
    return os.urandom(size)


def event_type(call_id: str) -> str:
    return f"{EVENT_PREFIX}.{call_id}" if call_id else EVENT_PREFIX


def build_content(call_id: str, device_id: str, key: bytes, index: int = 0) -> dict[str, Any]:
    return {
        "call_id": call_id,
        "device_id": device_id,
        "keys": [
            {"key": base64.b64encode(key).decode(), "index": index},
        ],
    }


def parse_content(content: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """``{device_id: {"key": bytes, "index": int}}`` に読み直す。"""
    out: dict[str, dict[str, Any]] = {}
    device_id = content.get("device_id")
    if not device_id:
        return out
    for item in content.get("keys") or []:
        raw = item.get("key")
        if not raw:
            continue
        try:
            key = base64.b64decode(raw)
        except (ValueError, TypeError) as exc:
            raise E2eeError(f"鍵の base64 が読めない: {raw!r}") from exc
        out[str(device_id)] = {"key": key, "index": int(item.get("index", 0))}
    return out


async def send_keys(client: httpx.AsyncClient, homeserver: str, access_token: str,
                    user_ids: Iterable[str], ev_type: str,
                    content: dict[str, Any]) -> None:
    """全デバイス宛て（``*``）に to-device で鍵を配る。"""
    messages: dict[str, dict[str, dict[str, Any]]] = {}
    for user_id in user_ids:
        messages[user_id] = {"*": content}
    resp = await client.put(
        f"{homeserver.rstrip('/')}/_matrix/client/v3/sendToDevice/"
        f"{ev_type}/{uuid.uuid4()}",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"messages": messages},
    )
    if resp.status_code != 200:
        raise E2eeError(f"sendToDevice が {resp.status_code}: {resp.text[:200]}")
