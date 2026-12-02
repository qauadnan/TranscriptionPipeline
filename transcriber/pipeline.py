"""decode -> chunk -> transcribe -> re-align timestamps -> clean up."""

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from .audio import AudioDecodeError, stream_pcm
from .chunking import chunk_stream
from .engine import Segment, TranscriptionEngine


@dataclass
class Transcript:
    source: str
    language: str
    duration: float
    model: str
    segments: list[Segment]

    @property
    def text(self) -> str:
        return " ".join(s.text for s in self.segments)

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "language": self.language,
            "duration": self.duration,
            "model": self.model,
            "text": self.text,
            "segments": [asdict(s) for s in self.segments],
        }


def transcribe_file(
    path: str | Path,
    engine: TranscriptionEngine,
    *,
    language: str | None = None,
    chunk_seconds: float = 300.0,
    on_progress: Callable[[float], None] | None = None,
) -> Transcript:
    """Transcribe an audio file of any length and format.

    `on_progress` is called with the number of seconds of audio processed so far.
    """
    path = Path(path)
    segments: list[Segment] = []
    detected = language
    duration = 0.0

    for chunk in chunk_stream(stream_pcm(path), chunk_seconds=chunk_seconds):
        result = engine.transcribe(chunk.samples, language=language)
        # Lock in the language detected on the first chunk with speech, so later
        # chunks can't flip language mid-transcript.
        if language is None and result.segments:
            language = result.language
        detected = language or result.language
        segments.extend(_shift(s, chunk.offset, chunk.duration) for s in result.segments)
        duration = chunk.offset + chunk.duration
        if on_progress:
            on_progress(duration)

    if duration == 0.0:
        raise AudioDecodeError("File contains no audio samples")

    return Transcript(
        source=path.name,
        language=detected or "unknown",
        duration=round(duration, 3),
        model=engine.name,
        segments=_clean(segments),
    )


def _shift(seg: Segment, offset: float, chunk_duration: float) -> Segment:
    """Move a chunk-relative segment onto the original file's timeline."""
    start = min(seg.start, chunk_duration)
    end = min(max(seg.end, start), chunk_duration)
    return replace(seg, start=offset + start, end=offset + end)


_WS = re.compile(r"\s+")


def _clean(segments: list[Segment]) -> list[Segment]:
    """Normalise whitespace, drop empty segments, round timestamps to ms."""
    cleaned = []
    for seg in segments:
        text = _WS.sub(" ", seg.text).strip()
        if text:
            cleaned.append(replace(seg, text=text, start=round(seg.start, 3), end=round(seg.end, 3)))
    return cleaned
