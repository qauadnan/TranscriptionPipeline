import numpy as np
import pytest

from transcriber.audio import SAMPLE_RATE
from transcriber.chunking import chunk_stream


def blocks(samples: np.ndarray, size: int = 1024):
    for i in range(0, len(samples), size):
        yield samples[i : i + size]


def noise(seconds: float) -> np.ndarray:
    return np.random.default_rng(0).uniform(-0.5, 0.5, int(seconds * SAMPLE_RATE)).astype(np.float32)


def test_short_audio_is_a_single_chunk():
    audio = noise(10)
    chunks = list(chunk_stream(blocks(audio), chunk_seconds=60, search_seconds=5))
    assert len(chunks) == 1
    assert chunks[0].offset == 0
    assert np.array_equal(chunks[0].samples, audio)


def test_cut_lands_in_the_pause_near_the_target():
    audio = noise(100)
    audio[57 * SAMPLE_RATE : 58 * SAMPLE_RATE] = 0  # a 1 s pause, 2-3 s before the 60 s target

    first, second = chunk_stream(blocks(audio), chunk_seconds=60, search_seconds=5)

    assert 57 <= first.duration <= 58
    assert second.offset == pytest.approx(first.duration)


def test_long_pause_beats_short_pause():
    audio = noise(100)
    audio[int(59.8 * SAMPLE_RATE) : int(60.0 * SAMPLE_RATE)] = 0  # 200 ms comma-like gap right at the target
    audio[56 * SAMPLE_RATE : 57 * SAMPLE_RATE] = 0  # 1 s sentence break further away

    first, _ = chunk_stream(blocks(audio), chunk_seconds=60, search_seconds=5)

    assert 56 <= first.duration <= 57


def test_without_a_pause_cut_stays_near_target():
    audio = np.full(100 * SAMPLE_RATE, 0.3, dtype=np.float32)
    first, _ = chunk_stream(blocks(audio), chunk_seconds=60, search_seconds=10)
    assert first.duration == pytest.approx(60, abs=0.1)


def test_chunks_reassemble_to_the_original_audio():
    audio = noise(250)
    chunks = list(chunk_stream(blocks(audio, size=777), chunk_seconds=30, search_seconds=3))

    assert len(chunks) >= 8
    assert [c.index for c in chunks] == list(range(len(chunks)))
    assert np.array_equal(np.concatenate([c.samples for c in chunks]), audio)
    for prev, nxt in zip(chunks, chunks[1:]):
        assert nxt.offset == pytest.approx(prev.offset + prev.duration)
        assert 27 <= prev.duration <= 33
