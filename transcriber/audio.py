"""Decode any audio/video container into 16 kHz mono float32 PCM.

PyAV ships its own FFmpeg build, so every format FFmpeg understands (WAV, MP3,
M4A/AAC, FLAC, OGG/Opus, WebM, MP4 video, ...) is handled by one code path
with no system-level dependency.
"""

import logging
from collections.abc import Iterator
from pathlib import Path

import av
import numpy as np

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000  # what Whisper-family models expect


class AudioDecodeError(ValueError):
    """The input is not a decodable audio file."""


def probe(path: Path) -> float:
    """Validate that `path` has decodable audio and return its duration in seconds (0.0 if unknown)."""
    try:
        with av.open(str(path)) as container:
            stream = _audio_stream(container)
            if next(container.decode(stream), None) is None:
                raise AudioDecodeError("File contains no audio samples")
            if stream.duration is not None and stream.time_base is not None:
                return float(stream.duration * stream.time_base)
            if container.duration is not None:
                return container.duration / av.time_base
            return 0.0
    except av.FFmpegError as exc:
        raise AudioDecodeError(f"Unsupported or corrupt audio file: {_describe(exc)}") from exc


def stream_pcm(path: Path) -> Iterator[np.ndarray]:
    """Yield the file's audio as consecutive blocks of 16 kHz mono float32 samples.

    Decoding is streamed packet by packet, so memory use does not grow with file length.
    Corrupt packets are skipped, as the ffmpeg CLI does: phone apps (e.g. WhatsApp)
    often append non-audio data after the last frame, which would otherwise fail the
    whole file. A file that is mostly corrupt is still rejected.
    """
    resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
    decoded = skipped = 0
    try:
        with av.open(str(path)) as container:
            stream = _audio_stream(container)
            for packet in container.demux(stream):
                try:
                    frames = packet.decode()
                except av.error.InvalidDataError:
                    skipped += 1
                    continue
                for frame in frames:
                    decoded += 1
                    for out in resampler.resample(frame):
                        yield out.to_ndarray().reshape(-1)
            for out in resampler.resample(None):  # flush buffered samples
                yield out.to_ndarray().reshape(-1)
    except av.FFmpegError as exc:
        raise AudioDecodeError(f"Failed to decode audio: {_describe(exc)}") from exc

    if skipped:
        log.warning("%s: skipped %d corrupt packet(s), decoded %d", Path(path).name, skipped, decoded)
    if skipped > decoded:
        raise AudioDecodeError("File is mostly corrupt: too many undecodable audio packets")


def _describe(exc: av.FFmpegError) -> str:
    # str(exc) includes the file path, which must not leak to API clients.
    return exc.strerror or type(exc).__name__


def _audio_stream(container: av.container.InputContainer) -> av.audio.stream.AudioStream:
    if not container.streams.audio:
        raise AudioDecodeError("File has no audio stream")
    return container.streams.audio[0]
