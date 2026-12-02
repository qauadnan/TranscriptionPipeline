import pytest

from transcriber.audio import AudioDecodeError
from transcriber.formats import to_srt, to_vtt
from transcriber.pipeline import Transcript, transcribe_file
from transcriber.engine import Segment

from .conftest import tone, write_audio


def test_long_file_timestamps_map_back_to_original_timeline(tmp_path, engine):
    path = write_audio(tmp_path / "long.wav", tone(100))
    progress = []

    t = transcribe_file(path, engine, chunk_seconds=30, on_progress=progress.append)

    assert len(engine.calls) == 4
    assert t.duration == pytest.approx(100, abs=0.01)
    assert t.segments[0].start == 0
    assert t.segments[-1].end == pytest.approx(100, abs=0.01)
    for prev, nxt in zip(t.segments, t.segments[1:]):
        assert nxt.start == pytest.approx(prev.end, abs=0.002)
    assert progress == sorted(progress) and progress[-1] == pytest.approx(100, abs=0.01)


def test_language_detected_on_first_chunk_is_reused(tmp_path, engine):
    path = write_audio(tmp_path / "long.wav", tone(70))

    t = transcribe_file(path, engine, chunk_seconds=30)

    assert [lang for _, lang in engine.calls] == [None, "en", "en"]
    assert t.language == "en"


def test_text_is_cleaned(tmp_path, engine):
    t = transcribe_file(write_audio(tmp_path / "a.wav", tone(2)), engine)
    assert t.segments[0].text == "chunk 0"
    assert t.text == "chunk 0"


def test_missing_file_raises(tmp_path, engine):
    with pytest.raises(AudioDecodeError):
        transcribe_file(tmp_path / "nope.wav", engine)


def test_subtitle_formats():
    t = Transcript("x.wav", "en", 3725.0, "fake", [Segment(0.0, 1.5, "Hello"), Segment(3661.5, 3725.0, "world")])

    assert to_srt(t) == "1\n00:00:00,000 --> 00:00:01,500\nHello\n\n2\n01:01:01,500 --> 01:02:05,000\nworld\n"
    assert to_vtt(t).startswith("WEBVTT\n\n00:00:00.000 --> 00:00:01.500\nHello\n")
