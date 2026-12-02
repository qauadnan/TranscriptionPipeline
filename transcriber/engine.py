"""Speech-to-text engines behind a small interface, so the pipeline doesn't depend on one vendor."""

import math
import threading
from dataclasses import dataclass
from typing import Protocol

import numpy as np


@dataclass(frozen=True)
class Segment:
    start: float  # seconds
    end: float
    text: str
    confidence: float | None = None  # exp(avg token log-prob), 0..1


@dataclass(frozen=True)
class EngineResult:
    segments: list[Segment]
    language: str


class TranscriptionEngine(Protocol):
    name: str

    def transcribe(self, audio: np.ndarray, language: str | None = None) -> EngineResult:
        """Transcribe 16 kHz mono float32 audio. Timestamps are relative to the start of `audio`."""
        ...


class WhisperEngine:
    """Local, open-source Whisper via faster-whisper (CTranslate2): no API key, runs on CPU or GPU."""

    def __init__(
        self,
        model_size: str = "base",
        device: str = "auto",
        compute_type: str = "auto",  # fastest the hardware supports, e.g. int8 on CPU, float16 on GPU
        num_workers: int = 1,
    ):
        self.name = f"faster-whisper/{model_size}"
        self._model_args = dict(
            model_size_or_path=model_size,
            device=device,
            compute_type=compute_type,
            num_workers=num_workers,
        )
        self._model = None
        self._lock = threading.Lock()

    def _load(self):
        # Loaded lazily: the model is a few hundred MB and downloads on first use.
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                self._model = WhisperModel(**self._model_args)
        return self._model

    def transcribe(self, audio: np.ndarray, language: str | None = None) -> EngineResult:
        segments, info = self._load().transcribe(
            audio,
            language=language,
            beam_size=5,
            vad_filter=True,  # skip silence: faster, and fewer hallucinations on non-speech
        )
        return EngineResult(
            segments=[
                Segment(s.start, s.end, s.text, round(math.exp(s.avg_logprob), 3))
                for s in segments
            ],
            language=info.language,
        )
