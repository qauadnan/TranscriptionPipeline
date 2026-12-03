# Transcription pipeline

[← Getting started](01-getting-started.md) · [README](../README.md) · Next: [Design decisions →](03-design-decisions.md)

This page explains how an audio file becomes a transcript: each stage, what it does and where the code is.

## Overview

```mermaid
flowchart LR
    A[/"Audio or video file<br/>any format, any length"/] --> B["1 · Decode & normalise<br/>PyAV → 16 kHz mono float32<br/><i>audio.py</i>"]
    B -->|"stream of PCM blocks"| C["2 · Chunk at pauses<br/>about 5 min each<br/><i>chunking.py</i>"]
    C -->|"one chunk at a time"| D["3 · Speech-to-text<br/>faster-whisper + VAD<br/><i>engine.py</i>"]
    D -->|"chunk-relative segments"| E["4 · Re-align timestamps<br/>chunk time → file time<br/><i>pipeline.py</i>"]
    E --> F["5 · Clean<br/>whitespace, empty segments,<br/>ms rounding"]
    F --> G[["6 · Format<br/>JSON · SRT · VTT · TXT<br/><i>formats.py</i>"]]
```

`transcribe_file()` in [pipeline.py](../transcriber/pipeline.py) runs stages 1 to 5 and returns a `Transcript`. The CLI and API then render it with one of the formatters (stage 6).

## How the stages work together

Decoding and chunking are generators, so audio flows through the pipeline one chunk at a time. At most about one chunk of decoded audio is in memory, however long the file is.

```mermaid
sequenceDiagram
    autonumber
    participant Caller as CLI / API worker
    participant P as transcribe_file()
    participant D as stream_pcm()
    participant C as chunk_stream()
    participant E as TranscriptionEngine

    Caller->>P: path, engine, language?
    loop for every chunk
        P->>C: next chunk
        loop until about 5 min (+ search window) is buffered
            C->>D: next PCM block
            D-->>C: 16 kHz mono float32 samples
        end
        C-->>P: AudioChunk(index, offset, samples)
        P->>E: transcribe(samples, language)
        E-->>P: segments relative to chunk, detected language
        P->>P: lock language after first chunk with speech
        P->>P: shift segments by chunk offset
        P-->>Caller: on_progress(seconds processed)
    end
    P->>P: clean segments
    P-->>Caller: Transcript
```

## Stage 1: Decode and normalise

[audio.py](../transcriber/audio.py) uses PyAV, which wraps FFmpeg's libraries and ships its own FFmpeg build. WAV, MP3, M4A/AAC, FLAC, OGG/Opus, WebM, and the audio track of video files (MP4, MOV) all go through the same code.

- `probe(path)` checks that the file can be decoded by decoding its first audio frame, and returns its duration. The API calls it on every upload.
- `stream_pcm(path)` decodes packet by packet and resamples to **16 kHz, mono, float32**, the format Whisper expects. Stereo is mixed down and 44.1/48 kHz audio is resampled.

```mermaid
flowchart TD
    S([open file with PyAV]) --> HA{"Has an audio stream?"}
    HA -- no --> E1[["AudioDecodeError:<br/>File has no audio stream"]]
    HA -- yes --> RP["Read next packet"]
    RP --> DEC{"Packet decodes?"}
    DEC -- no --> SK["skipped += 1<br/>skip it, keep going"]
    DEC -- yes --> RS["Resample frames to<br/>16 kHz mono float32"]
    RS --> Y[/"yield PCM block"/]
    SK --> MORE{"More packets?"}
    Y --> MORE
    MORE -- yes --> RP
    MORE -- no --> FL["Flush resampler"]
    FL --> CHK{"skipped > decoded?"}
    CHK -- yes --> E2[["AudioDecodeError:<br/>File is mostly corrupt"]]
    CHK -- no --> OK([done, warning logged if any were skipped])
```

A corrupt packet is skipped and logged rather than failing the whole file, which is also what the ffmpeg command-line tool does. A file that is *mostly* corrupt is still rejected. Error messages never include server file paths.

## Stage 2: Chunk at pauses

[chunking.py](../transcriber/chunking.py) re-slices the stream into chunks of about `chunk_seconds` (300 s by default). Each cut goes at the **quietest point within ±10% of the target length** (at most ±15 s), so words aren't cut in half.

```mermaid
flowchart TD
    IN[/"PCM block from decoder"/] --> BUF["Append to buffer"]
    BUF --> ENOUGH{"buffer ≥ target + search?"}
    ENOUGH -- no --> IN
    ENOUGH -- yes --> WIN["Look at window<br/>target − search … target + search"]
    WIN --> EN["Energy per 100 ms frame"]
    EN --> SM["Smooth over 5 frames (≈ 0.5 s)<br/>so a sentence break beats a comma pause"]
    SM --> ORD["Visit frames from the middle outwards<br/>so ties land near the target"]
    ORD --> CUT["Cut at centre of quietest frame"]
    CUT --> EMIT[/"yield AudioChunk(index, offset, samples)"/]
    EMIT --> REST["Keep the remainder in the buffer"]
    REST --> ENOUGH
    IN -. "stream finished" .-> LAST[/"yield remaining audio as last chunk"/]
```

```mermaid
flowchart LR
    subgraph EX["Example: 12-minute MP3, target 300 s, search window ±15 s"]
        direction LR
        C0["<b>Chunk 0</b><br/>0 → 299.4 s"] -->|"cut at sentence break<br/>299.4 s<br/>(window 285 – 315 s)"| C1["<b>Chunk 1</b><br/>299.4 → 596.0 s"]
        C1 -->|"cut at sentence break<br/>596.0 s<br/>(window 584.4 – 614.4 s)"| C2["<b>Chunk 2</b><br/>596.0 s → end<br/>(remainder)"]
    end
```

## Stage 3: Speech-to-text

[engine.py](../transcriber/engine.py) defines a small `TranscriptionEngine` protocol. The pipeline depends only on it:

```mermaid
classDiagram
    class TranscriptionEngine {
        <<Protocol>>
        +name: str
        +transcribe(audio, language) EngineResult
    }
    class WhisperEngine {
        +name: str
        -_model: WhisperModel
        -_load()
        +transcribe(audio, language) EngineResult
    }
    class FakeEngine {
        <<tests>>
        +transcribe(audio, language) EngineResult
    }
    class EngineResult {
        +segments: list~Segment~
        +language: str
    }
    class Segment {
        +start: float
        +end: float
        +text: str
        +confidence: float
    }
    TranscriptionEngine <|.. WhisperEngine
    TranscriptionEngine <|.. FakeEngine
    WhisperEngine ..> EngineResult
    EngineResult o-- Segment
```

`WhisperEngine` uses faster-whisper with `beam_size=5` and `vad_filter=True`. The voice-activity filter skips silence, which is faster and stops Whisper inventing text during silence or music. The model loads the first time it is needed (thread-safe), and `name` is `faster-whisper/<size>`. Each segment's confidence is `exp(avg_logprob)`, a value from 0 to 1.

## Stage 4: Re-align timestamps

Whisper returns timestamps relative to the start of the chunk. Each segment is clamped to the chunk's length and shifted by the chunk's offset onto the original file's timeline:

```
start = offset + min(seg.start, chunk_duration)
end   = offset + min(max(seg.end, start), chunk_duration)
```

The language detected on the first chunk that contains speech is then passed to every later chunk, so the transcript can't switch language partway through.

## Stage 5: Clean

Whitespace is normalised, empty segments are dropped and timestamps are rounded to the millisecond. If the file produced no audio at all, `AudioDecodeError("File contains no audio samples")` is raised.

## Stage 6: Output formats

[formats.py](../transcriber/formats.py) renders a `Transcript`:

| Format | Media type | Used for |
|---|---|---|
| `json` | `application/json` | APIs and search indexing. Structured, with confidence for each segment |
| `srt` | `application/x-subrip` | Subtitles |
| `vtt` | `text/vtt` | Web video players |
| `txt` | `text/plain` | Feeding an LLM to summarise, or a RAG system |

Every output records `model` and `language`, so you can always tell which model version produced a transcript.
