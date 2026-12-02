"""Serialise a Transcript for downstream consumers (APIs, subtitle players, search indexing)."""

import json

from .pipeline import Transcript


def _timestamp(seconds: float, ms_sep: str) -> str:
    ms = round(seconds * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02}{ms_sep}{ms:03}"


def to_json(t: Transcript) -> str:
    return json.dumps(t.to_dict(), ensure_ascii=False, indent=2) + "\n"


def to_srt(t: Transcript) -> str:
    return "\n".join(
        f"{i}\n{_timestamp(s.start, ',')} --> {_timestamp(s.end, ',')}\n{s.text}\n"
        for i, s in enumerate(t.segments, 1)
    )


def to_vtt(t: Transcript) -> str:
    cues = "\n".join(
        f"{_timestamp(s.start, '.')} --> {_timestamp(s.end, '.')}\n{s.text}\n" for s in t.segments
    )
    return "WEBVTT\n\n" + cues


def to_text(t: Transcript) -> str:
    return t.text + "\n"


FORMATTERS = {"json": to_json, "srt": to_srt, "vtt": to_vtt, "txt": to_text}
MEDIA_TYPES = {
    "json": "application/json",
    "srt": "application/x-subrip",
    "vtt": "text/vtt",
    "txt": "text/plain",
}
