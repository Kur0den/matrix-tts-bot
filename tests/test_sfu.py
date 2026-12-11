"""SFU（LiveKit の接続先）まわりのテスト。"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from ttbot import sfu
from ttbot.config import MatrixConfig


def test_pick_livekit_service_from_transports():
    transports = [
        {"type": "other", "livekit_service_url": "https://nope"},
        {"type": "livekit", "livekit_service_url": "https://lk.example.org"},
    ]
    assert sfu.pick_livekit_service(transports) == "https://lk.example.org"
    assert sfu.pick_livekit_service([{"type": "other"}]) is None


def test_build_sfu_request_trims_slash():
    url, body = sfu.build_sfu_request("https://lk.example.org/", "!r:x", {"a": 1})
    assert url == "https://lk.example.org/sfu/get"
    assert body == {"room": "!r:x", "openid_token": {"a": 1}}


def test_parse_sfu_response_requires_url_and_token():
    cfg = sfu.parse_sfu_response({"url": "wss://lk", "jwt": "t"})
    assert cfg.url == "wss://lk" and cfg.token == "t"
    with pytest.raises(sfu.SfuError):
        sfu.parse_sfu_response({"url": "wss://lk"})


def test_hs256_jwt_roundtrip_identity():
    token = sfu.hs256_jwt({"sub": "@bot:example.org:DEV"}, "secret")
    assert sfu.jwt_identity(token) == "@bot:example.org:DEV"


def test_jwt_identity_returns_none_for_garbage():
    assert sfu.jwt_identity("not-a-jwt") is None


def test_self_hosted_config_uses_env_keys():
    cfg = MatrixConfig(user_id="@bot:example.org", device_id="DEV")
    env = {"LIVEKIT_URL": "wss://lk", "LIVEKIT_API_KEY": "key",
           "LIVEKIT_API_SECRET": "secret"}
    result = sfu.self_hosted_config(cfg, "!r:x", environ=env)
    assert result is not None
    assert result.url == "wss://lk"
    assert sfu.jwt_identity(result.token) == "@bot:example.org:DEV"
    assert sfu.self_hosted_config(cfg, "!r:x", environ={}) is None


async def test_resolve_sfu_walks_openid_and_sfu_get():
    cfg = MatrixConfig(homeserver="https://hs", user_id="@bot:hs", device_id="DEV",
                       access_token="tok")
    calls: list[str] = []
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.url.path.endswith("/rtc/transports"):
            return httpx.Response(200, json={"transports": [
                {"type": "livekit", "livekit_service_url": "https://lk"}]})
        if request.url.path.endswith("/openid/request_token"):
            seen["openid_path"] = request.url.raw_path.decode()
            seen["openid_body"] = request.content.decode()
            return httpx.Response(200, json={"access_token": "openid"})
        if request.url.path == "/sfu/get":
            import json
            body = json.loads(request.content)
            assert body["room"] == "!r:hs"
            return httpx.Response(200, json={"url": "wss://lk", "jwt": "jwt-1"})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await sfu.resolve_sfu(client, cfg, "!r:hs")
    assert result.url == "wss://lk"
    assert result.token == "jwt-1"
    assert calls[0].endswith("/rtc/transports")
    # OpenID はユーザーごとのパスで、user_id はエスケープされる
    assert seen["openid_path"] == "/_matrix/client/v3/user/%40bot%3Ahs/openid/request_token"
    assert seen["openid_body"] == "{}"


async def test_get_openid_reports_error():
    cfg = MatrixConfig(homeserver="https://hs", user_id="@bot:hs", device_id="DEV",
                       access_token="tok")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"errcode": "M_UNRECOGNIZED"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(sfu.SfuError, match="OpenID"):
            await sfu.get_openid(client, cfg)
