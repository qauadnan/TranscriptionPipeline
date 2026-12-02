from pathlib import Path

import av
import numpy as np
import pytest

from transcriber.audio import SAMPLE_RATE
from transcriber.engine import EngineResult, Segment

CODECS = {".wav": "pcm_s16le", ".mp3": "libmp3lame", ".flac": "flac", ".m4a": "aac", ".ogg": "libopus"}


def tone(seconds: float, rate: int = SAMPLE_RATE, channels: int = 1) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    wave = (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    return np.tile(wave, (channels, 1))


def write_audio(path: Path, samples: np.ndarray, rate: int = SAMPLE_RATE) -> Path:
    """Encode (channels, n) float samples into whatever format `path`'s extension implies."""
    samples = np.atleast_2d(samples)
    layout = "mono" if samples.shape[0] == 1 else "stereo"
    pcm = (np.clip(samples, -1, 1) * 32767).astype(np.int16)
    interleaved = pcm.T.reshape(1, -1)
    with av.open(str(path), "w") as container:
        stream = container.add_stream(CODECS[path.suffix], rate=48_000 if path.suffix == ".ogg" else rate, layout=layout)
        frame = av.AudioFrame.from_ndarray(interleaved, format="s16", layout=layout)
        frame.sample_rate = rate
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    return path


class FakeEngine:
    """Returns one segment spanning each chunk, and records what it was called with."""

    name = "fake"

    def __init__(self, language: str = "en"):
        self.language = language
        self.calls: list[tuple[int, str | None]] = []

    def transcribe(self, audio: np.ndarray, language: str | None = None) -> EngineResult:
        self.calls.append((len(audio), language))
        duration = len(audio) / SAMPLE_RATE
        return EngineResult([Segment(0.0, duration, f"  chunk   {len(self.calls) - 1} ")], self.language)


@pytest.fixture
def engine() -> FakeEngine:
    return FakeEngine()
