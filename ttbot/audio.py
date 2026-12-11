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
