# Transcription Pipeline

A transcription service that turns an audio file in any common format, and of any length, into text with timestamps for each segment. The output is JSON, SRT, WebVTT or plain text. The pipeline can be used as a **CLI** or through an **HTTP API**.

```mermaid
flowchart LR
    A[/"Audio file<br/>any format"/] --> B["Decode & normalise<br/>PyAV → 16 kHz mono"]
    B --> C["Chunk at pauses<br/>bounded memory"]
    C --> D["Speech-to-text<br/>faster-whisper"]
    D --> E["Re-align timestamps<br/>chunk → file time"]
    E --> F["Clean<br/>text"]
    F --> G[["JSON · SRT · VTT · TXT"]]
```

## Quick start

Requires Python 3.11+. FFmpeg does **not** need to be installed, because PyAV bundles it.

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip ...

python -m transcriber samples/sample.wav -f srt   # CLI
uvicorn transcriber.api:create_app --factory      # API, docs at http://127.0.0.1:8000/docs
pytest                                            # tests: fast, no model download
```

The Whisper model (about 150 MB for `base`) downloads automatically on first use.

## Documentation

| # | Document | What it covers |
|---|---|---|
| 1 | [Getting started](docs/01-getting-started.md) | Install, CLI options, API configuration, library use, example output, tests, project layout |
| 2 | [Transcription pipeline](docs/02-transcription-pipeline.md) | Each stage from audio file to transcript: decoding, chunking at pauses, the engine, timestamp alignment, output formats |
| 3 | [Design decisions](docs/03-design-decisions.md) | Why faster-whisper, how formats and long files are handled, bugs found with real audio, known limitations |
| 4 | [API reference](docs/04-api-reference.md) | Endpoints, job lifecycle, status codes, and production additions |
| 5 | [System design](docs/05-system-design.md) | Production design (not implemented): concurrent uploads, storage, retries and recovery |

## Project layout

```
transcriber/
├── audio.py       decode any format to 16 kHz mono float32
├── chunking.py    split the stream into ~5-minute chunks at pauses
├── engine.py      TranscriptionEngine interface + faster-whisper
├── pipeline.py    decode → chunk → transcribe → re-align → clean
├── formats.py     JSON, SRT, WebVTT, plain text
├── cli.py         command-line interface
└── api.py         FastAPI service with asynchronous jobs
tests/             21 tests, all using a fake engine
docs/              the documentation above
samples/           sample audio and its JSON / SRT output
```
