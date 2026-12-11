"""LiveKit に参加して TTS の音声を流す。

送信は「喋ったときだけダッと流す」のではなく、**常に等速で 20ms ずつ**流す。
sleep の積み重ねでペースが崩れると、受け側のジッター buffer が途切れて
ぶちぶち・ノイズになるため、締切時刻を基準に送る。
"""

from __future__ import annotations

import asyncio
from collections import deque
from typing import Any

import numpy as np
from livekit import rtc

from . import audio
from .sfu import SfuConfig, jwt_identity

FRAME_MS = 20
TAIL_MS = 200


class CallError(RuntimeError):
    pass


async def _once(pcm: np.ndarray):
    yield pcm


class CallSession:
    """1部屋ぶんの LiveKit セッション（音声だけ）。"""

    def __init__(self, room_id: str, sfu: SfuConfig, key: bytes | None = None,
                 identity: str | None = None, log: Any = None):
        self.room_id = room_id
        self.sfu = sfu
        self.key = key
        self.identity = identity or jwt_identity(sfu.token) or "tts-bot"
        self.log = log
        self.room = rtc.Room()
        self._source: rtc.AudioSource | None = None
        self._connected = False
        self._lock = asyncio.Lock()
        self._buffer: deque[bytes] = deque()
        self._pump_task: asyncio.Task | None = None
        self._silence = bytes(audio.LIVEKIT_RATE // 1000 * FRAME_MS * 2)

    @property
    def connected(self) -> bool:
        return self._connected

    async def connect(self) -> None:
        if self.key is None:
            # 暗号化していない部屋では他クライアントも E2EE 無しで入る。
            # こちらだけ暗号化すると音が復号されないので、E2EE を切って繋ぐ。
            options = rtc.RoomOptions(auto_subscribe=False)
        else:
            options = rtc.RoomOptions(
                auto_subscribe=False,
                encryption=rtc.E2EEOptions(key_provider_options=rtc.KeyProviderOptions()),
            )
        await self.room.connect(self.sfu.url, self.sfu.token, options)

        if self.key is not None:
            manager = self.room.e2ee_manager
            if manager is not None and manager.key_provider is not None:
                manager.key_provider.set_key(self.identity, self.key, 0)

        self.room.on("disconnected", self._on_disconnected)
        await self._publish_audio()
        self._pump_task = asyncio.create_task(self._pump())
        self._connected = True
        if self.log:
            self.log.info("livekit.connected", room_id=self.room_id,
                          identity=self.identity, e2ee=self.key is not None)

    def _on_disconnected(self, *args: Any) -> None:
        self._connected = False
        if self.log:
            self.log.warning("livekit.disconnected_by_server", room_id=self.room_id,
                             args=[str(a) for a in args][:2])

    async def _publish_audio(self) -> None:
        self._source = rtc.AudioSource(audio.LIVEKIT_RATE, 1, queue_size_ms=2000)
        track = rtc.LocalAudioTrack.create_audio_track("tts", self._source)
        await self.room.local_participant.publish_track(
            track,
            rtc.TrackPublishOptions(
                source=rtc.TrackSource.SOURCE_MICROPHONE,
                # DTX（無音を送らない最適化）は受け側で切れ目がプチッと鳴ることがあるので切る。
                # red はパケットロス対策の冗長化。
                dtx=False,
                red=True,
            ),
        )

    async def _pump(self) -> None:
        """20ms ごとに、バッファがあれば音を、無ければ無音を流す。"""
        loop = asyncio.get_running_loop()
        frame_dur = FRAME_MS / 1000
        next_at = loop.time()
        while True:
            chunk = self._buffer.popleft() if self._buffer else self._silence
            frame = rtc.AudioFrame(
                chunk, audio.LIVEKIT_RATE, 1,
                samples_per_channel=len(chunk) // 2,
            )
            await self._source.capture_frame(frame)
            next_at += frame_dur
            delay = next_at - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            else:
                # 追いつけないほど詰まったら基準を取り直す（遅れを溜めない）
                next_at = loop.time()

    async def speak(self, pcm: np.ndarray) -> None:
        """48kHz mono の PCM をバッファに積み、流れ終わるまで待つ。"""
        await self.speak_stream(_once(pcm))

    def feed(self, pcm: np.ndarray) -> None:
        self._buffer.extend(audio.frame_chunks(pcm, audio.LIVEKIT_RATE, FRAME_MS))

    async def speak_stream(self, chunks) -> None:
        """PCM のかたまりを順に受け取りながら流す（合成と再生を重ねる）。"""
        if not self._connected or self._source is None:
            raise CallError("通話に繋がってない")
        async with self._lock:
            async for pcm in chunks:
                self.feed(pcm)
            while self._buffer:
                await asyncio.sleep(FRAME_MS / 1000)
            await asyncio.sleep(TAIL_MS / 1000)

    async def close(self) -> None:
        if self._pump_task is not None:
            self._pump_task.cancel()
            self._pump_task = None
        try:
            await self.room.disconnect()
        finally:
            self._connected = False
            if self.log:
                self.log.info("livekit.disconnected", room_id=self.room_id)
