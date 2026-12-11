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


def test_streaming_reader_handles_split_header_and_data():
    """ヘッダもデータも途中で切れて届いても、届いたぶんだけ PCM になる。"""
    original = np.arange(200, dtype=np.int16)
    wav = _wav(original, 48000, channels=1)
    reader = audio.StreamingWavReader()
    parts: list[np.ndarray] = []
    for i in range(0, len(wav), 7):        # 7バイトずつ、境界をまたがせて食わせる
        parts.extend(reader.feed(wav[i:i + 7]))
    joined = np.concatenate(parts)
    assert joined.tolist() == original.tolist()
    assert reader.rate == 48000
    assert reader.channels == 1


def test_streaming_reader_downmixes_stereo():
    left = np.array([100, 200], dtype=np.int16)
    right = np.array([300, 400], dtype=np.int16)
    interleaved = np.stack([left, right], axis=1).reshape(-1)
    wav = _wav(interleaved, 48000, channels=2)
    reader = audio.StreamingWavReader()
    out = np.concatenate(reader.feed(wav))
    assert out.tolist() == [200, 300]


def test_streaming_reader_rejects_non_wav():
    reader = audio.StreamingWavReader()
    try:
        reader.feed(b"not a wav at all")
    except ValueError as exc:
        assert "WAV" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("エラーにならない")


def test_stream_framer_keeps_remainder_across_chunks():
    """端数のたびに 0 埋めすると無音が挟まるので、次のチャンクに持ち越す。"""
    framer = audio.StreamFramer(960)
    pcm = np.arange(2000, dtype=np.int16)
    frames: list[np.ndarray] = []
    for i in range(0, pcm.size, 137):          # 端数が毎回変わるように食わせる
        frames.extend(framer.feed(pcm[i:i + 137]))
    frames.append(framer.flush())
    joined = np.concatenate(frames)
    assert all(f.size == 960 for f in frames)
    assert joined[:pcm.size].tolist() == pcm.tolist()
    assert not joined[pcm.size:].any()          # 最後のぶんだけ 0 で埋まる


def test_stream_framer_has_no_gaps_for_exact_multiples():
    framer = audio.StreamFramer(960)
    tone = np.ones(960 * 5, dtype=np.int16)
    out = []
    for i in range(0, tone.size, 500):
        out.extend(framer.feed(tone[i:i + 500]))
    joined = np.concatenate(out)
    assert joined.tolist() == tone.tolist()
