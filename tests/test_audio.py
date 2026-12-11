"""WAV 変換・リサンプルのテスト。"""

from __future__ import annotations

import io
import wave

import numpy as np

from ttbot import audio


def _wav(pcm: np.ndarray, rate: int, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.astype("<i2").tobytes())
    return buf.getvalue()


def test_decode_wav_stereo_to_mono():
    left = np.array([100, 200, 300], dtype=np.int16)
    right = np.array([300, 200, 100], dtype=np.int16)
    interleaved = np.stack([left, right], axis=1).reshape(-1)
    pcm, rate = audio.decode_wav(_wav(interleaved, 24000, channels=2))
    assert rate == 24000
    assert pcm.tolist() == [200, 200, 200]


def test_resample_changes_length_but_keeps_peak():
    src = np.array([0, 1000, -1000, 0], dtype=np.int16)
    out = audio.resample(src, 24000, 48000)
    assert out.size == 8
    assert out.dtype == np.int16
    assert int(np.max(np.abs(out))) > 0


def test_resample_is_noop_at_same_rate():
    src = np.array([1, 2, 3], dtype=np.int16)
    assert audio.resample(src, 48000, 48000).tolist() == [1, 2, 3]


def test_frame_chunks_pads_last_frame():
    pcm = np.ones(48000 // 100 * 3, dtype=np.int16)  # 30ms
    chunks = list(audio.frame_chunks(pcm, 48000, frame_ms=20))
    assert len(chunks) == 2
    assert all(len(c) == 48000 // 1000 * 20 * 2 for c in chunks)
