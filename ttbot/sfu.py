"""LiveKit の接続先とトークンを取る。

- 場所: 部屋側（MSC4143 transports / call.member の foci）
- トークン: 自分のホームサーバの OpenID を出して /sfu/get に渡す
- 自前 LiveKit がある場合は API キーで JWT を直接作る
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from .config import MatrixConfig
from .matrixrtc import membership_id

TRANSPORT_PATHS = (
    "/_matrix/client/v1/rtc/transports",
    "/_matrix/client/unstable/org.matrix.msc4143/rtc/transports",
)
OPENID_PATH = "/_matrix/client/v3/user/{user_id}/openid/request_token"


class SfuError(RuntimeError):
    """LiveKit の接続先やトークンが取れない。"""


@dataclass(frozen=True)
class SfuConfig:
    url: str
    token: str
    service_url: str = ""


def pick_livekit_service(transports: list[dict[str, Any]]) -> str | None:
    for transport in transports:
        if transport.get("type") == "livekit" and transport.get("livekit_service_url"):
            return str(transport["livekit_service_url"])
    return None


def build_sfu_request(service_url: str, room_id: str,
                      openid_token: dict[str, Any],
                      device_id: str | None = None) -> tuple[str, dict[str, Any]]:
    body: dict[str, Any] = {"room": room_id, "openid_token": openid_token}
    if device_id:
        # lk-jwt-service はこれで identity を `@user:server:DEVICE` にする。
        # 無いと `@user:server:`（デバイス空）になり、Element が参加者と結びつけられない。
        body["device_id"] = device_id
    return (f"{service_url.rstrip('/')}/sfu/get", body)


def parse_sfu_response(payload: dict[str, Any]) -> SfuConfig:
    url = payload.get("url")
    token = payload.get("jwt")
    if not url or not token:
        raise SfuError(f"/sfu/get の返事がおかしい: {sorted(payload)}")
    return SfuConfig(url=str(url), token=str(token))


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def hs256_jwt(payload: dict[str, Any], secret: str) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    signing = f"{_b64(json.dumps(header, separators=(',', ':')).encode())}." \
              f"{_b64(json.dumps(payload, separators=(',', ':')).encode())}"
    signature = hmac.new(secret.encode(), signing.encode(), hashlib.sha256).digest()
    return f"{signing}.{_b64(signature)}"


def jwt_identity(token: str) -> str | None:
    """JWT の sub を読む（署名は見ない。identity の確認用）。"""
    parts = token.split(".")
    if len(parts) < 2:
        return None
    body = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(body))
    except (ValueError, json.JSONDecodeError):
        return None
    sub = payload.get("sub")
    return str(sub) if sub else None


def self_hosted_config(cfg: MatrixConfig, room_id: str,
                       environ: dict[str, str] | None = None) -> SfuConfig | None:
    """LIVEKIT_URL / API_KEY / API_SECRET があれば自前 SFU の JWT を作る。"""
    env = os.environ if environ is None else environ
    url = env.get("LIVEKIT_URL")
    key = env.get("LIVEKIT_API_KEY")
    secret = env.get("LIVEKIT_API_SECRET")
    if not (url and key and secret):
        return None
    identity = membership_id(cfg.user_id, cfg.device_id)
    now = int(time.time())
    token = hs256_jwt(
        {
            "sub": identity,
            "iss": key,
            "nbf": now - 10,
            "exp": now + 6 * 60 * 60,
            "name": cfg.user_id,
            "video": {
                "room": room_id,
                "roomJoin": True,
                "canPublish": True,
                "canSubscribe": True,
            },
        },
        secret,
    )
    return SfuConfig(url=url, token=token, service_url=url)


async def fetch_transports(client: httpx.AsyncClient, cfg: MatrixConfig) -> list[dict[str, Any]]:
    headers = {"Authorization": f"Bearer {cfg.access_token}"}
    last: Exception | None = None
    for path in TRANSPORT_PATHS:
        try:
            resp = await client.get(f"{cfg.homeserver.rstrip('/')}{path}", headers=headers)
        except httpx.HTTPError as exc:
            last = exc
            continue
        if resp.status_code == 200:
            data = resp.json()
            transports = data.get("transports") or []
            if transports:
                return list(transports)
        last = SfuError(f"{path} が {resp.status_code}")
    if last:
        raise SfuError(f"transports が取れない: {last}")
    raise SfuError("transports が空")


async def get_openid(client: httpx.AsyncClient, cfg: MatrixConfig) -> dict[str, Any]:
    path = OPENID_PATH.format(user_id=quote(cfg.user_id, safe=""))
    resp = await client.post(
        f"{cfg.homeserver.rstrip('/')}{path}",
        headers={"Authorization": f"Bearer {cfg.access_token}"},
        json={},
    )
    if resp.status_code != 200:
        raise SfuError(f"OpenID が {resp.status_code}: {resp.text[:200]}")
    return resp.json()


async def resolve_sfu(client: httpx.AsyncClient, cfg: MatrixConfig,
                      room_id: str,
                      service_url: str | None = None) -> SfuConfig:
    """部屋の LiveKit に繋ぐための (url, token) を取る。"""
    local = self_hosted_config(cfg, room_id)
    if local is not None:
        return local
    if service_url is None:
        service_url = pick_livekit_service(await fetch_transports(client, cfg))
    if not service_url:
        raise SfuError("この部屋には livekit の focus が無い（Element Call の通話じゃない？）")
    openid = await get_openid(client, cfg)
    endpoint, body = build_sfu_request(service_url, room_id, openid, cfg.device_id)
    resp = await client.post(endpoint, json=body)
    if resp.status_code in (400, 422):
        # device_id を受け付けない実装なら、素の body でやり直す
        body.pop("device_id", None)
        resp = await client.post(endpoint, json=body)
    if resp.status_code != 200:
        raise SfuError(f"{endpoint} が {resp.status_code}: {resp.text[:200]}")
    result = parse_sfu_response(resp.json())
    return SfuConfig(url=result.url, token=result.token, service_url=service_url)
