# Design decisions

[← Transcription pipeline](02-transcription-pipeline.md) · [README](../README.md) · Next: [API reference →](04-api-reference.md)

This page explains why the pipeline is built the way it is, what testing with real audio taught us, and what is still missing.

## Speech-to-text engine: faster-whisper (open-source Whisper)

- **Why Whisper:** it has strong accuracy across accents and noise, it is multilingual, and it detects the language automatically. It also returns timestamps for each segment directly.
- **Why the faster-whisper runtime:** it uses CTranslate2, which is about 4× faster than the reference implementation at the same accuracy. On CPU it runs with int8 quantisation (`compute_type="auto"` picks int8 on CPU and float16 on GPU), and it includes a voice-activity-detection (VAD) filter. The VAD filter skips silence, which speeds things up and reduces Whisper's tendency to invent text during silence or music.
- **Why local rather than a hosted API:** the audio never leaves our infrastructure, which matters for healthcare and finance customers. There is no charge per minute, and no API key is needed to run this project. The trade-off is that we have to run the compute ourselves.
- **Not locked in:** the pipeline depends only on the small `TranscriptionEngine` protocol. Moving to a hosted service (OpenAI, Deepgram, AssemblyAI) or a GPU cluster means adding one class. The tests use a `FakeEngine` that implements the same protocol.

```mermaid
flowchart LR
    P["pipeline.py"] --> I{{"TranscriptionEngine<br/>protocol"}}
    I --> W["WhisperEngine<br/>faster-whisper, local<br/><b>implemented</b>"]
    I --> F["FakeEngine<br/>tests<br/><b>implemented</b>"]
    I -.-> H["Hosted engine<br/>OpenAI · Deepgram · AssemblyAI<br/><i>one new class</i>"]
    I -.-> G["GPU cluster engine<br/><i>one new class</i>"]
```

## Handling different audio formats

- **A single decode path built on PyAV**, which wraps FFmpeg's libraries and ships its own FFmpeg build. WAV, MP3, M4A/AAC, FLAC, OGG/Opus, WebM, and even video files (MP4 or MOV, where the audio track is extracted) all go through the same code. There is no system dependency, and we don't shell out to an `ffmpeg` command.
- **Normalisation:** every input is resampled to **16 kHz, mono, float32**, the format the model expects. Stereo is mixed down to mono, and sample rates of 44.1 or 48 kHz are resampled.
- **Validated by decoding, not by extension or MIME type,** because both can be wrong. The API checks each upload as it arrives by opening it and decoding the first audio frame. A file that is not audio, is corrupt, or has no audio track is rejected straight away with **HTTP 415**, rather than being accepted and failing later. Error messages never include server file paths.
- **Tolerant of damaged data:** a corrupt packet is skipped and logged, rather than failing the whole file, which is what the ffmpeg command-line tool does too. This came from a real WhatsApp voice note. WhatsApp adds non-audio data after the last MP3 frame, and the first version rejected the file because of it. A file that is *mostly* corrupt is still rejected.
- **Tested** by encoding a 44.1 kHz stereo signal into 5 real codecs and checking that each decodes to 16 kHz mono with the correct duration. A further test copies the WhatsApp case by adding junk to the end of an MP3.

```mermaid
flowchart LR
    subgraph Inputs["Any container or codec"]
        direction TB
        wav["WAV"]
        mp3["MP3"]
        m4a["M4A / AAC"]
        flac["FLAC"]
        ogg["OGG / Opus"]
        webm["WebM"]
        mp4["MP4 / MOV video"]
    end
    Inputs --> PY["PyAV<br/>(bundled FFmpeg)"]
    PY --> N["16 kHz · mono · float32"]
    N --> M["Whisper"]
```

## Handling long audio files

Whisper already processes audio in 30-second windows internally. However, if a 3-hour file is handed to it in one piece, the whole decoded file is held in memory (about 700 MB of float32 data), there is no progress reporting, and a failure near the end throws away all the work. So:

1. **Streaming decode:** audio is decoded frame by frame, and the whole file is never in memory.
2. **Chunking at pauses:** the stream is re-sliced into chunks of about 5 minutes. Each cut is placed at the **quietest point within ±10% of the target length** (at most ±15 s), so words are not split. Energy is smoothed over roughly 0.5 seconds, so a sentence break is preferred over a short gap at a comma. Where there is no pause at all (music, constant noise), the cut stays close to the target length rather than drifting to the edge of the search window.
3. **Timestamp re-alignment:** timestamps for each segment are relative to its chunk. They are shifted by the chunk's offset onto the original file's timeline, and clamped to the chunk's bounds.
4. **Consistent language:** the language detected on the first chunk that contains speech is reused for all later chunks, so the transcript can't switch language halfway through.
5. **Memory use is bounded** by the size of one chunk, whatever the file length. Each chunk is also a natural unit of work for **progress reporting, checkpointing, retries and parallel processing** (see [System design](05-system-design.md)).

```mermaid
flowchart LR
    subgraph Without["Without chunking"]
        direction TB
        a1["3-hour file"] --> a2["≈ 700 MB in memory"]
        a2 --> a3["No progress"]
        a3 --> a4["Failure at 2h50m<br/>= start over"]
    end
    subgraph With["With chunking"]
        direction TB
        b1["3-hour file"] --> b2["≈ one 5-min chunk in memory"]
        b2 --> b3["Progress after every chunk"]
        b3 --> b4["Retry / resume per chunk,<br/>chunks can run in parallel"]
    end
```

**Validated with the real model:** a 12-minute MP3 was cut into 3 chunks, at 299.4 s and 596.0 s, both at sentence breaks. It was transcribed in about 115 s on a laptop CPU with the `base` model, roughly 6× faster than real time, and the timestamps run continuously across chunk boundaries.

### Bugs found by testing with real audio

Testing against real audio caught two bugs, and the unit tests now cover both:

- With audio that never goes quiet, every frame tied on energy, so the cut always landed at the *start* of the search window and chunks came out too short. **Fix:** break ties in favour of the frame closest to the target length.
- A cut at a short comma pause split a sentence across two chunks. Whisper then guessed the rest of the sentence at the end of the first chunk, and the next chunk transcribed it again, so text appeared twice. **Fix:** smooth the energy so longer pauses win.

## Processing the result for downstream use

- **Clean-up:** whitespace is normalised, empty segments are dropped, and timestamps are rounded to the millisecond.
- **Confidence for each segment** (exp of the average token log-probability). Downstream systems can use it to flag segments for human review.
- **Output formats:** JSON (structured, for APIs and search indexing), SRT and WebVTT (subtitles and video players), and plain text (for an LLM to summarise or feed into a RAG system).
- The output records `model` and `language`, so you can always tell which model version produced a transcript.

```mermaid
flowchart LR
    T["Transcript"] --> J["JSON"] --> J2["APIs · search index"]
    T --> S["SRT / WebVTT"] --> S2["Subtitles · video players"]
    T --> X["Plain text"] --> X2["LLM summary · RAG"]
    T --> C{"confidence < threshold?"} -- yes --> R["Flag for human review"]
```

## Language detection on short clips

On a 4-second English WhatsApp clip, the `base` model guessed Arabic, because a few seconds of audio isn't much to detect a language from. Passing `language=en` gave the right text ("Hello, hello, how are you?"). For this reason the API accepts an optional `language` parameter. A larger model (`small` or bigger) detects languages more reliably, but is slower.

## Known limitations and next steps

- No speaker diarisation (who spoke when). The next step would be pyannote.audio, merging speaker turns with Whisper segments by timestamp overlap.
- Segment timestamps are Whisper's segment-level timestamps. `word_timestamps=True` would give timing for each word, at some extra cost.
- The API stores jobs in memory, so they are lost on restart, and chunks are processed one after another within a single process. [System design](05-system-design.md) describes the production design.
- The upload size limit is checked after Starlette has buffered the upload in a temporary file. In production, large files should go straight to object storage.
- No authentication or rate limiting yet.
