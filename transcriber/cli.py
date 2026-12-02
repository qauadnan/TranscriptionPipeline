"""Command-line entry point: python -m transcriber <audio> [--format json|srt|vtt|txt]."""

import argparse
import sys
from pathlib import Path

from .audio import AudioDecodeError, probe
from .engine import WhisperEngine
from .formats import FORMATTERS
from .pipeline import transcribe_file


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="transcriber",
        description="Transcribe an audio file into text with per-segment timestamps.",
    )
    parser.add_argument("audio", type=Path, help="audio or video file (wav, mp3, m4a, flac, ogg, mp4, ...)")
    parser.add_argument("-f", "--format", choices=FORMATTERS, default="json")
    parser.add_argument("-o", "--output", type=Path, help="write here instead of stdout")
    parser.add_argument("--model", default="base", help="whisper model size: tiny, base, small, medium, large-v3")
    parser.add_argument("--language", help="ISO code such as 'en'; auto-detected if omitted")
    parser.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"])
    parser.add_argument("--chunk-seconds", type=float, default=300.0, help="max length of each processing chunk")
    args = parser.parse_args(argv)

    if not args.audio.is_file():
        parser.error(f"file not found: {args.audio}")

    try:
        total = probe(args.audio)
        engine = WhisperEngine(args.model, device=args.device)

        def progress(done: float) -> None:
            pct = f" ({min(done / total, 1):.0%})" if total else ""
            print(f"\rtranscribed {done:,.0f}s{pct}", end="", file=sys.stderr, flush=True)

        transcript = transcribe_file(
            args.audio,
            engine,
            language=args.language,
            chunk_seconds=args.chunk_seconds,
            on_progress=progress,
        )
    except AudioDecodeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(file=sys.stderr)

    rendered = FORMATTERS[args.format](transcript)
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdout.write(rendered)
    return 0
