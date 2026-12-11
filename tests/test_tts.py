"""VOICEVOX クライアントのテスト（HTTP はモック）。"""

from __future__ import annotations

import io
import json
import wave

import httpx
import numpy as np

from ttbot.config import VoicevoxConfig
from ttbot.tts import Voice, VoicevoxClient, VoicevoxError


def _wav(pcm: np.ndarray, rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.astype("<i2").tobytes())
    return buf.getvalue()


async def _client(handler) -> VoicevoxClient:
    client = VoicevoxClient(VoicevoxConfig())
    await client.start()
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                      base_url="http://voicevox")
    return client


async def test_synthesize_applies_user_params_and_returns_48k():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/audio_query":
            seen["speaker"] = request.url.params.get("speaker")
            return httpx.Response(200, json={"accent_phrases": []})
        if request.url.path == "/synthesis":
            seen["query"] = json.loads(request.content)
            return httpx.Response(200, content=_wav(np.ones(24000, dtype=np.int16), 24000))
        return httpx.Response(404)

    client = await _client(handler)
    pcm, rate = await client.synthesize("てすと", Voice(speaker=8, params={"speed": 1.5}))
    assert rate == 48000
    assert pcm.size == 48000 * 2 - 0 or pcm.size >= 47990  # 1秒ぶんが48kHzに伸びる
    assert seen["speaker"] == "8"
    assert seen["query"]["speedScale"] == 1.5
    assert seen["query"]["outputSamplingRate"] == 48000
    assert seen["query"]["outputStereo"] is False


async def test_resolve_speaker_by_name_and_style():
    speakers = [{
        "name": "四国めたん",
        "styles": [{"name": "ノーマル", "id": 2}, {"name": "あまあま", "id": 0}],
    }]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/speakers":
            return httpx.Response(200, json=speakers)
        return httpx.Response(404)

    client = await _client(handler)
    assert await client.resolve_speaker("四国めたん") == 2
    assert await client.resolve_speaker("あまあま") == 0
    assert await client.resolve_speaker(5) == 5
    try:
        await client.resolve_speaker("いない人")
    except VoicevoxError:
        pass
    else:  # pragma: no cover
        raise AssertionError("未知の話者でエラーにならない")


async def test_synthesis_error_is_raised():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/audio_query":
            return httpx.Response(500, text="boom")
        return httpx.Response(404)

    client = await _client(handler)
    try:
        await client.synthesize("x", Voice(speaker=1))
    except VoicevoxError as exc:
        assert "audio_query" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("エラーにならない")


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


async def test_stream_synthesis_yields_progressive_pcm():
    """streaming_synthesis の WAV を、届いた順に PCM にする。"""
    pcm = np.arange(4800, dtype=np.int16)
    wav = _wav(pcm, 48000)
    pieces = [wav[i:i + 41] for i in range(0, len(wav), 41)]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/audio_query":
            return httpx.Response(200, json={})
        if request.url.path == "/streaming_synthesis":
            return httpx.Response(200, stream=_Chunks(pieces),
                                  headers={"content-type": "audio/wav"})
        return httpx.Response(404)

    client = await _client(handler)
    parts = [p async for p in client.stream("てすと", Voice(speaker=1))]
    assert len(parts) > 3                      # 一気にではなく小分けで来る
    assert np.concatenate(parts).tolist() == pcm.tolist()


async def test_stream_falls_back_when_engine_lacks_streaming():
    pcm = np.arange(100, dtype=np.int16)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/audio_query":
            return httpx.Response(200, json={})
        if request.url.path == "/streaming_synthesis":
            return httpx.Response(404)
        if request.url.path == "/synthesis":
            return httpx.Response(200, content=_wav(pcm, 48000))
        return httpx.Response(404)

    client = await _client(handler)
    parts = [p async for p in client.stream("てすと", Voice(speaker=1))]
    assert len(parts) == 1
    assert parts[0].tolist() == pcm.tolist()
