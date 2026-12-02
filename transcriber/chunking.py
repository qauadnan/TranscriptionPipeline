"""Split a long PCM stream into bounded chunks, cutting at the quietest nearby point.

Why chunk at all, when Whisper already windows audio internally?
  * bounded memory: we never hold the whole decoded file, only ~one chunk
  * progress reporting and per-chunk checkpoints / retries
  * chunks are independent units of work that can be fanned out to workers

Cutting in a pause (instead of at a fixed sample) avoids splitting a word in half.
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

import numpy as np

from .audio import SAMPLE_RATE

_FRAME = SAMPLE_RATE // 10  # 100 ms energy frames
_SMOOTH_FRAMES = 5


@dataclass(frozen=True)
class AudioChunk:
    index: int
    offset: float  # start of this chunk in the original file, seconds
    samples: np.ndarray

    @property
    def duration(self) -> float:
        return len(self.samples) / SAMPLE_RATE


def chunk_stream(
    blocks: Iterable[np.ndarray],
    chunk_seconds: float = 300.0,
    search_seconds: float | None = None,
) -> Iterator[AudioChunk]:
    """Re-slice arbitrary-sized PCM blocks into ~`chunk_seconds` chunks.

    Each cut is placed at the lowest-energy 100 ms frame within
    ±`search_seconds` (default: 10% of the chunk, at most 15 s) of the target length.
    """
    if search_seconds is None:
        search_seconds = min(15.0, chunk_seconds / 10)
    target = int(chunk_seconds * SAMPLE_RATE)
    search = int(search_seconds * SAMPLE_RATE)
    if not 0 < search < target:
        raise ValueError("search_seconds must be positive and smaller than chunk_seconds")

    pending: list[np.ndarray] = []
    pending_len = 0
    offset = 0  # samples already emitted
    index = 0

    for block in blocks:
        pending.append(block)
        pending_len += len(block)
        if pending_len < target + search:
            continue
        buf = np.concatenate(pending)
        while len(buf) >= target + search:
            cut = quietest_point(buf, target - search, target + search)
            yield AudioChunk(index, offset / SAMPLE_RATE, buf[:cut])
            index += 1
            offset += cut
            buf = buf[cut:]
        pending, pending_len = [buf], len(buf)

    if pending_len:
        yield AudioChunk(index, offset / SAMPLE_RATE, np.concatenate(pending))


def quietest_point(samples: np.ndarray, lo: int, hi: int) -> int:
    """Index of the centre of the quietest 100 ms frame in samples[lo:hi].

    Frame energy is averaged over its ±200 ms neighbourhood, so a long pause
    between sentences wins over a brief gap at a comma.
    """
    window = samples[lo:hi]
    n = len(window) // _FRAME
    energy = np.square(window[: n * _FRAME].reshape(n, _FRAME)).mean(axis=1)
    padded = np.pad(energy, _SMOOTH_FRAMES // 2, mode="edge")
    energy = np.convolve(padded, np.ones(_SMOOTH_FRAMES) / _SMOOTH_FRAMES, mode="valid")
    # Visit frames from the middle outwards so that, with no clear pause
    # (music, constant noise), we cut at the target length rather than the window edge.
    order = np.argsort(np.abs(np.arange(n) - n / 2), kind="stable")
    best = int(order[np.argmin(energy[order])])
    return lo + best * _FRAME + _FRAME // 2
