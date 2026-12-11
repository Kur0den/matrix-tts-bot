"""LiveKit に参加して TTS の音声を流す。"""

from __future__ import annotations

import asyncio
from typing import Any

import numpy as np
from livekit import rtc

from . import audio
from .sfu import SfuConfig, jwt_identity

VIDEO_W, VIDEO_H = 160, 120


class CallError(RuntimeError):
    pass


class CallSession:
    """1部屋ぶんの LiveKit セッション。"""

    def __init__(self, room_id: str, sfu: SfuConfig, key: bytes | None = None,
                 identity: str | None = None, log: Any = None):
        self.room_id = room_id
        self.sfu = sfu
        self.key = key
        self.identity = identity or jwt_identity(sfu.token) or "tts-bot"
        self.log = log
        self.room = rtc.Room()
        self._source: rtc.AudioSource | None = None
        self._video_task: asyncio.Task | None = None
        self._connected = False
        self._lock = asyncio.Lock()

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
        await self._publish_video()
        self._video_task = asyncio.create_task(self._keep_video_alive())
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
        self._source = rtc.AudioSource(audio.LIVEKIT_RATE, 1)
        track = rtc.LocalAudioTrack.create_audio_track("tts", self._source)
        await self.room.local_participant.publish_track(
            track,
            rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE),
        )

    async def _publish_video(self) -> None:
        self._vsource = rtc.VideoSource(VIDEO_W, VIDEO_H)
        track = rtc.LocalVideoTrack.create_video_track("camera", self._vsource)
        await self.room.local_participant.publish_track(
            track,
            rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_CAMERA),
        )
        await self._capture_black()

    async def _capture_black(self) -> None:
        frame = rtc.VideoFrame(
            VIDEO_W, VIDEO_H, rtc.VideoBufferType.RGBA, bytes(VIDEO_W * VIDEO_H * 4)
        )
        self._vsource.capture_frame(frame)  # 同期API

    async def _keep_video_alive(self) -> None:
        try:
            while True:
                await asyncio.sleep(1.0)
                await self._capture_black()
        except asyncio.CancelledError:  # pragma: no cover - 終了時
            raise

    async def speak(self, pcm: np.ndarray, frame_ms: int = 20) -> None:
        """48kHz mono の PCM を順番に流す。"""
        if not self._connected or self._source is None:
            raise CallError("通話に繋がってない")
        async with self._lock:
            for chunk in audio.frame_chunks(pcm, audio.LIVEKIT_RATE, frame_ms):
                frame = rtc.AudioFrame(
                    chunk, audio.LIVEKIT_RATE, 1,
                    samples_per_channel=len(chunk) // 2,
                )
                await self._source.capture_frame(frame)
                await asyncio.sleep(frame_ms / 1000)
            await self._drain()

    async def _drain(self, ms: int = 200) -> None:
        pad = np.zeros(int(audio.LIVEKIT_RATE * ms / 1000), dtype=np.int16)
        for chunk in audio.frame_chunks(pad, audio.LIVEKIT_RATE, 20):
            frame = rtc.AudioFrame(chunk, audio.LIVEKIT_RATE, 1,
                                  samples_per_channel=len(chunk) // 2)
            await self._source.capture_frame(frame)
            await asyncio.sleep(0.02)

    async def close(self) -> None:
        if self._video_task is not None:
            self._video_task.cancel()
            self._video_task = None
        try:
            await self.room.disconnect()
        finally:
            self._connected = False
            if self.log:
                self.log.info("livekit.disconnected", room_id=self.room_id)
