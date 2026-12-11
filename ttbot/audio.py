"""WAV → PCM16 48kHz mono への変換。"""

from __future__ import annotations

import io
import wave
from typing import Iterator

import numpy as np

LIVEKIT_RATE = 48000


def decode_wav(data: bytes) -> tuple[np.ndarray, int]:
    """WAV バイト列を (int16 の 1次元配列, サンプルレート) にする。"""
    with wave.open(io.BytesIO(data), "rb") as wf:
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        rate = wf.getframerate()
        frames = wf.readframes(wf.getnframes())
    if width != 2:
        raise ValueError(f"16bit PCM 以外の WAV は扱えない: sampwidth={width}")
    pcm = np.frombuffer(frames, dtype="<i2")
    if channels > 1:
        pcm = pcm.reshape(-1, channels).mean(axis=1).astype(np.int16)
    return pcm, rate


def resample(pcm: np.ndarray, src_rate: int, dst_rate: int = LIVEKIT_RATE) -> np.ndarray:
    """線形補間でサンプルレートを変える。"""
    if src_rate == dst_rate or pcm.size == 0:
        return pcm.astype(np.int16, copy=False)
    duration = pcm.size / float(src_rate)
    n_out = max(1, int(round(duration * dst_rate)))
    src_x = np.linspace(0.0, duration, pcm.size, endpoint=False)
    dst_x = np.linspace(0.0, duration, n_out, endpoint=False)
    out = np.interp(dst_x, src_x, pcm.astype(np.float32))
    return np.clip(out, -32768, 32767).astype(np.int16)


def to_48k(pcm: np.ndarray, src_rate: int) -> np.ndarray:
    return resample(pcm, src_rate, LIVEKIT_RATE)


def frame_chunks(pcm: np.ndarray, sample_rate: int = LIVEKIT_RATE,
                 frame_ms: int = 20) -> Iterator[bytes]:
    """10〜20ms ずつに切って LiveKit に渡せる bytes にする。"""
    samples = max(1, int(sample_rate * frame_ms / 1000))
    for start in range(0, pcm.size, samples):
        chunk = pcm[start:start + samples]
        if chunk.size < samples:
            chunk = np.pad(chunk, (0, samples - chunk.size))
        yield chunk.astype("<i2").tobytes()


def silence(ms: int, sample_rate: int = LIVEKIT_RATE) -> np.ndarray:
    return np.zeros(int(sample_rate * ms / 1000), dtype=np.int16)


class StreamingWavReader:
    """WAV を少しずつ受け取って、届いたぶんだけ PCM にする。

    `streaming_synthesis` は RIFF ヘッダの data サイズが不定なので、
    ヘッダを自前で読み、以降を逐次 int16 にほぐす。
    """

    def __init__(self) -> None:
        self._buf = bytearray()
        self._header_done = False
        self.channels = 1
        self.rate = LIVEKIT_RATE
        self.bits = 16

    def feed(self, data: bytes) -> list[np.ndarray]:
        self._buf.extend(data)
        if not self._header_done and not self._parse_header():
            return []
        usable = len(self._buf) // 2 * 2
        if usable == 0:
            return []
        raw = bytes(self._buf[:usable])
        del self._buf[:usable]
        pcm = np.frombuffer(raw, dtype="<i2")
        if self.channels > 1:
            whole = pcm.size // self.channels * self.channels
            pcm = pcm[:whole].reshape(-1, self.channels).mean(axis=1).astype(np.int16)
        return [pcm] if pcm.size else []

    def _parse_header(self) -> bool:
        buf = self._buf
        if len(buf) < 12:
            return False
        if bytes(buf[0:4]) != b"RIFF" or bytes(buf[8:12]) != b"WAVE":
            raise ValueError("WAV じゃないストリームが来た")
        pos = 12
        while True:
            if len(buf) < pos + 8:
                return False
            chunk_id = bytes(buf[pos:pos + 4])
            size = int.from_bytes(buf[pos + 4:pos + 8], "little")
            if chunk_id == b"fmt ":
                if len(buf) < pos + 8 + 16:
                    return False
                body = buf[pos + 8:pos + 24]
                self.channels = int.from_bytes(body[2:4], "little")
                self.rate = int.from_bytes(body[4:8], "little")
                self.bits = int.from_bytes(body[14:16], "little")
                if self.bits != 16:
                    raise ValueError(f"16bit 以外の WAV は扱えない: {self.bits}bit")
                pos += 8 + size + (size & 1)
                continue
            if chunk_id == b"data":
                del buf[:pos + 8]
                self._header_done = True
                return True
            pos += 8 + size + (size & 1)


class StreamFramer:
    """バラバラの長さで届く PCM を、ちょうど frame_samples ずつに切り直す。

    端数をその場で 0 埋めすると、分割が来るたびに一瞬の無音が挟まって
    プツプツ鳴る。余りは次のチャンクに持ち越す。
    """

    def __init__(self, frame_samples: int):
        self.frame_samples = frame_samples
        self._pending = np.zeros(0, dtype=np.int16)

    def feed(self, pcm: np.ndarray) -> list[np.ndarray]:
        pcm = pcm.astype(np.int16, copy=False)
        buf = pcm if self._pending.size == 0 else np.concatenate([self._pending, pcm])
        usable = (buf.size // self.frame_samples) * self.frame_samples
        if usable == 0:
            self._pending = buf
            return []
        frames = [buf[i:i + self.frame_samples]
                  for i in range(0, usable, self.frame_samples)]
        self._pending = buf[usable:]
        return frames

    def flush(self) -> np.ndarray:
        """残りを取り出す（最後だけ 0 で埋める）。"""
        if self._pending.size == 0:
            return np.zeros(0, dtype=np.int16)
        rest = self._pending
        self._pending = np.zeros(0, dtype=np.int16)
        return np.pad(rest, (0, self.frame_samples - rest.size))
