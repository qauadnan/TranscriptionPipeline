import numpy as np
import pytest

from transcriber.audio import SAMPLE_RATE, AudioDecodeError, probe, stream_pcm

from .conftest import CODECS, tone, write_audio


@pytest.mark.parametrize("suffix", list(CODECS))
def test_every_format_decodes_to_16k_mono(tmp_path, suffix):
    path = write_audio(tmp_path / f"clip{suffix}", tone(3.0, rate=44_100, channels=2), rate=44_100)

    assert probe(path) == pytest.approx(3.0, abs=0.1)
    pcm = np.concatenate(list(stream_pcm(path)))
    assert pcm.dtype == np.float32
    assert pcm.ndim == 1
    # lossy codecs add a little encoder padding
    assert len(pcm) / SAMPLE_RATE == pytest.approx(3.0, abs=0.1)


def test_trailing_junk_after_last_frame_is_skipped(tmp_path):
    # Mirrors a real WhatsApp export: valid MP3 followed by non-audio bytes.
    path = write_audio(tmp_path / "voice.mp3", tone(3.0, rate=48_000, channels=2), rate=48_000)
    path.write_bytes(path.read_bytes() + b"165,1699,6,17844," * 20 + b"\xaa" * 200)

    pcm = np.concatenate(list(stream_pcm(path)))

    assert len(pcm) / SAMPLE_RATE == pytest.approx(3.0, abs=0.1)


def test_garbage_file_is_rejected(tmp_path):
    path = tmp_path / "notes.mp3"
    path.write_bytes(b"this is not audio" * 100)
    with pytest.raises(AudioDecodeError):
        probe(path)


def test_empty_file_is_rejected(tmp_path):
    path = tmp_path / "empty.wav"
    path.write_bytes(b"")
    with pytest.raises(AudioDecodeError):
        probe(path)
