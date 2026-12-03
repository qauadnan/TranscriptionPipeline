# Getting started

[← Back to README](../README.md) · Next: [Transcription pipeline →](02-transcription-pipeline.md)

This page covers installing the project, running it from the command line or as an HTTP API, and running the tests.

## Requirements

- Python 3.11 or newer.
- FFmpeg does **not** need to be installed, because PyAV bundles it.
- The Whisper model (about 150 MB for `base`) downloads automatically the first time it is used.

## Install

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip ...
```

## Ways to use it

```mermaid
flowchart LR
    U(["You"])
    U -->|"python -m transcriber file.mp3"| CLI["CLI<br/>transcriber/cli.py"]
    U -->|"HTTP POST / GET"| API["HTTP API<br/>transcriber/api.py"]
    U -->|"import transcriber"| LIB["Python library<br/>transcribe_file()"]
    CLI --> P["Transcription pipeline<br/>transcriber/pipeline.py"]
    API --> P
    LIB --> P
    P --> OUT[["JSON · SRT · WebVTT · TXT"]]
```

### Command line

```bash
python -m transcriber samples/sample.wav                     # JSON to stdout
python -m transcriber talk.mp3 -f srt -o talk.srt            # subtitles
python -m transcriber talk.m4a --model small --language en   # bigger model, skip language detection
```

| Option | Default | Meaning |
|---|---|---|
| `-f`, `--format` | `json` | Output format: `json`, `srt`, `vtt` or `txt` |
| `-o`, `--output` | stdout | Write to this file instead of standard output |
| `--model` | `base` | Whisper model size: `tiny`, `base`, `small`, `medium`, `large-v3` |
| `--language` | auto-detected | ISO language code, such as `en` |
| `--device` | `auto` | `auto`, `cpu` or `cuda` |
| `--chunk-seconds` | `300` | Maximum length of each processing chunk |

Progress is printed to stderr while the file is transcribed. The command exits with code `2` if the file isn't decodable audio.

### HTTP API

```bash
uvicorn transcriber.api:create_app --factory                                  # OpenAPI docs at http://127.0.0.1:8000/docs
curl -F "file=@samples/sample.wav" http://127.0.0.1:8000/v1/transcriptions   # -> 202 {"id": "...", "status": "queued"}
curl http://127.0.0.1:8000/v1/transcriptions/<id>                            # status, progress, result
curl "http://127.0.0.1:8000/v1/transcriptions/<id>?format=srt"               # srt | vtt | txt
```

The API is configured with environment variables:

| Variable | Default | Meaning |
|---|---|---|
| `WHISPER_MODEL` | `base` | Whisper model size |
| `WORKERS` | `1` | How many transcription jobs run at the same time |
| `MAX_UPLOAD_MB` | `500` | Largest upload accepted |
| `DATA_DIR` | `data` | Where uploads are stored (in `DATA_DIR/uploads`) |

See the [API reference](04-api-reference.md) for every endpoint.

### Python library

```python
from transcriber import WhisperEngine, transcribe_file

transcript = transcribe_file("talk.mp3", WhisperEngine("base"), language="en")
print(transcript.text)
```

## Example output

This is [samples/sample.json](../samples/sample.json):

```json
{
  "source": "sample.wav",
  "language": "en",
  "duration": 25.455,
  "model": "faster-whisper/base",
  "text": "Welcome to the transcription pipeline demo. This service accepts audio in many formats, ...",
  "segments": [
    { "start": 0.0,  "end": 10.0, "text": "Welcome to the transcription pipeline demo. This service accepts audio in many formats, such as Wave, MP3, and M4A.", "confidence": 0.896 },
    { "start": 10.0, "end": 16.0, "text": "Long recordings are split into chunks at natural pauses, so no words are cut in half.", "confidence": 0.896 },
    ...
  ]
}
```

## Tests

```bash
pytest
```

The tests are fast and don't download the model. There are 21 of them in [tests/](../tests/): 5 real codecs, a damaged file, chunking edge cases, timestamp alignment and the API. All of them use a fake engine in place of Whisper.

## Project layout

| File | Responsibility |
|---|---|
| [transcriber/audio.py](../transcriber/audio.py) | Validates and decodes any container or codec into a stream of 16 kHz mono float32 audio |
| [transcriber/chunking.py](../transcriber/chunking.py) | Re-slices that stream into chunks of about 5 minutes, cutting at the quietest point near each boundary |
| [transcriber/engine.py](../transcriber/engine.py) | `TranscriptionEngine` interface, plus the faster-whisper implementation |
| [transcriber/pipeline.py](../transcriber/pipeline.py) | Runs the pipeline: decode → chunk → transcribe → shift timestamps → clean |
| [transcriber/formats.py](../transcriber/formats.py) | JSON, SRT, WebVTT and plain-text output |
| [transcriber/cli.py](../transcriber/cli.py) | Command-line interface with progress reporting |
| [transcriber/api.py](../transcriber/api.py) | FastAPI service: asynchronous jobs, upload validation, polling |
| [tests/](../tests/) | 21 tests, all using a fake engine |

```mermaid
flowchart TD
    cli["cli.py"] --> pipeline["pipeline.py"]
    api["api.py"] --> pipeline
    cli --> formats["formats.py"]
    api --> formats
    cli --> audio
    api --> audio
    pipeline --> audio["audio.py"]
    pipeline --> chunking["chunking.py"]
    pipeline --> engine["engine.py"]
    chunking --> audio
    formats --> pipeline
    engine -.->|"lazy import"| fw[("faster-whisper")]
    audio -.-> av[("PyAV / FFmpeg")]
```
