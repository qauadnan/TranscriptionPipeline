# Transcription Pipeline

A transcription service that turns an audio file in any common format, and of any length, into text with timestamps for each segment. The output is JSON, SRT, WebVTT or plain text. The pipeline can be used as a **CLI** or through an **HTTP API**.

```
 audio file ──► decode & normalise ──► chunk at pauses ──► speech-to-text ──► re-align timestamps ──► clean ──► JSON / SRT / VTT / TXT
 (any format)   PyAV → 16 kHz mono     bounded memory      faster-whisper    chunk → file time        text      formatters
```

## Quick start

Requires Python 3.11+. FFmpeg does **not** need to be installed, because PyAV bundles it.

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip ...

# CLI
python -m transcriber samples/sample.wav                     # JSON to stdout
python -m transcriber talk.mp3 -f srt -o talk.srt            # subtitles
python -m transcriber talk.m4a --model small --language en   # bigger model, skip language detection

# API (OpenAPI docs at http://127.0.0.1:8000/docs)
uvicorn transcriber.api:create_app --factory
curl -F "file=@samples/sample.wav" http://127.0.0.1:8000/v1/transcriptions   # -> 202 {"id": "...", "status": "queued"}
curl http://127.0.0.1:8000/v1/transcriptions/<id>                            # status, progress, result
curl "http://127.0.0.1:8000/v1/transcriptions/<id>?format=srt"               # srt | vtt | txt

# Tests: fast, and no model download needed
pytest
```

The Whisper model (about 150 MB for `base`) downloads automatically on first use. You can configure the API with the environment variables `WHISPER_MODEL`, `WORKERS`, `MAX_UPLOAD_MB` and `DATA_DIR`.

### Example output (`samples/sample.json`)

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

## Project layout

| File | Responsibility |
|---|---|
| [transcriber/audio.py](transcriber/audio.py) | Validates and decodes any container or codec into a stream of 16 kHz mono float32 audio |
| [transcriber/chunking.py](transcriber/chunking.py) | Re-slices that stream into chunks of about 5 minutes, cutting at the quietest point near each boundary |
| [transcriber/engine.py](transcriber/engine.py) | `TranscriptionEngine` interface, plus the faster-whisper implementation |
| [transcriber/pipeline.py](transcriber/pipeline.py) | Runs the pipeline: decode → chunk → transcribe → shift timestamps → clean |
| [transcriber/formats.py](transcriber/formats.py) | JSON, SRT, WebVTT and plain-text output |
| [transcriber/cli.py](transcriber/cli.py) | Command-line interface with progress reporting |
| [transcriber/api.py](transcriber/api.py) | FastAPI service: asynchronous jobs, upload validation, polling |
| [tests/](tests/) | 21 tests: 5 real codecs, a damaged file, chunking edge cases, timestamp alignment and the API, all using a fake engine |

---

## Part 1: Design decisions

### Speech-to-text engine: faster-whisper (open-source Whisper)

- **Why Whisper:** it has strong accuracy across accents and noise, it is multilingual, and it detects the language automatically. It also returns timestamps for each segment directly.
- **Why the faster-whisper runtime:** it uses CTranslate2, which is about 4× faster than the reference implementation at the same accuracy. On CPU it runs with int8 quantisation (`compute_type="auto"` picks int8 on CPU and float16 on GPU), and it includes a voice-activity-detection (VAD) filter. The VAD filter skips silence, which speeds things up and reduces Whisper's tendency to invent text during silence or music.
- **Why local rather than a hosted API:** the audio never leaves our infrastructure, which matters for healthcare and finance customers. There is no charge per minute, and no API key is needed to run this project. The trade-off is that we have to run the compute ourselves.
- **Not locked in:** the pipeline depends only on the small `TranscriptionEngine` protocol. Moving to a hosted service (OpenAI, Deepgram, AssemblyAI) or a GPU cluster means adding one class. The tests use a `FakeEngine` that implements the same protocol.

### Handling different audio formats

- **A single decode path built on PyAV**, which wraps FFmpeg's libraries and ships its own FFmpeg build. WAV, MP3, M4A/AAC, FLAC, OGG/Opus, WebM, and even video files (MP4 or MOV, where the audio track is extracted) all go through the same code. There is no system dependency, and we don't shell out to an `ffmpeg` command.
- **Normalisation:** every input is resampled to **16 kHz, mono, float32**, the format the model expects. Stereo is mixed down to mono, and sample rates of 44.1 or 48 kHz are resampled.
- **Validated by decoding, not by extension or MIME type,** because both can be wrong. The API checks each upload as it arrives by opening it and decoding the first audio frame. A file that is not audio, is corrupt, or has no audio track is rejected straight away with **HTTP 415**, rather than being accepted and failing later. Error messages never include server file paths.
- **Tolerant of damaged data:** a corrupt packet is skipped and logged, rather than failing the whole file, which is what the ffmpeg command-line tool does too. This came from a real WhatsApp voice note. WhatsApp adds non-audio data after the last MP3 frame, and the first version rejected the file because of it. A file that is *mostly* corrupt is still rejected.
- **Tested** by encoding a 44.1 kHz stereo signal into 5 real codecs and checking that each decodes to 16 kHz mono with the correct duration. A further test copies the WhatsApp case by adding junk to the end of an MP3.

### Handling long audio files

Whisper already processes audio in 30-second windows internally. However, if a 3-hour file is handed to it in one piece, the whole decoded file is held in memory (about 700 MB of float32 data), there is no progress reporting, and a failure near the end throws away all the work. So:

1. **Streaming decode:** audio is decoded frame by frame, and the whole file is never in memory.
2. **Chunking at pauses:** the stream is re-sliced into chunks of about 5 minutes. Each cut is placed at the **quietest point within ±10% of the target length**, so words are not split. Energy is smoothed over roughly 0.5 seconds, so a sentence break is preferred over a short gap at a comma. Where there is no pause at all (music, constant noise), the cut stays close to the target length rather than drifting to the edge of the search window.
3. **Timestamp re-alignment:** timestamps for each segment are relative to its chunk. They are shifted by the chunk's offset onto the original file's timeline, and clamped to the chunk's bounds.
4. **Consistent language:** the language detected on the first chunk that contains speech is reused for all later chunks, so the transcript can't switch language halfway through.
5. **Memory use is bounded** by the size of one chunk, whatever the file length. Each chunk is also a natural unit of work for **progress reporting, checkpointing, retries and parallel processing** (see Part 2).

**Validated with the real model:** a 12-minute MP3 was cut into 3 chunks, at 299.4 s and 596.0 s, both at sentence breaks. It was transcribed in about 115 s on a laptop CPU with the `base` model, roughly 6× faster than real time, and the timestamps run continuously across chunk boundaries.

Testing against real audio caught two bugs, and the unit tests now cover both:
- With audio that never goes quiet, every frame tied on energy, so the cut always landed at the *start* of the search window and chunks came out too short. **Fix:** break ties in favour of the frame closest to the target length.
- A cut at a short comma pause split a sentence across two chunks. Whisper then guessed the rest of the sentence at the end of the first chunk, and the next chunk transcribed it again, so text appeared twice. **Fix:** smooth the energy so longer pauses win.

### Processing the result for downstream use

- **Clean-up:** whitespace is normalised, empty segments are dropped, and timestamps are rounded to the millisecond.
- **Confidence for each segment** (exp of the average token log-probability). Downstream systems can use it to flag segments for human review.
- **Output formats:** JSON (structured, for APIs and search indexing), SRT and WebVTT (subtitles and video players), and plain text (for an LLM to summarise or feed into a RAG system).
- The output records `model` and `language`, so you can always tell which model version produced a transcript.

### Language detection on short clips

On a 4-second English WhatsApp clip, the `base` model guessed Arabic, because a few seconds of audio isn't much to detect a language from. Passing `language=en` gave the right text ("Hello, hello, how are you?"). For this reason the API accepts an optional `language` parameter. A larger model (`small` or bigger) detects languages more reliably, but is slower.

### Known limitations and next steps

- No speaker diarisation (who spoke when). The next step would be pyannote.audio, merging speaker turns with Whisper segments by timestamp overlap.
- Segment timestamps are Whisper's segment-level timestamps. `word_timestamps=True` would give timing for each word, at some extra cost.
- The API stores jobs in memory, so they are lost on restart, and chunks are processed one after another within a single process. Part 2 describes the production design.
- The upload size limit is checked after Starlette has buffered the upload in a temporary file. In production, large files should go straight to object storage (see Part 2).
- No authentication or rate limiting yet.

---

## Part 2: System design (not implemented)

The design below takes the service from a single process to production. It keeps the same pipeline and the same engine interface.

```
 client ──(1) request upload URL──► API (stateless, autoscaled)
   │                                   │  creates job row in PostgreSQL
   └──(2) PUT audio (presigned)──► Object storage (S3 / GCS / Blob)
                                       │
                                   (3) API validates, enqueues chunk tasks
                                       ▼
                                  Queue (SQS / RabbitMQ / Redis Streams) ──► dead-letter queue ──► alerts
                                       ▼
                                  Workers (GPU/CPU, model loaded once, autoscaled on queue depth)
                                       │  read audio from object storage
                                       │  write chunk results ─► PostgreSQL
                                       │  write transcript ────► object storage
                                       ▼
 client ◄──(4) webhook, or poll GET /v1/transcriptions/{id}
```

### How would you handle concurrent uploads?

- **Separate accepting uploads from transcribing them.** The API tier is stateless and does only cheap work: authenticate, validate, create a job record, put a message on the queue, and return `202 Accepted`. Transcription is CPU- or GPU-heavy and runs on a separate pool of workers. A spike in uploads therefore never slows the API down.
- **Large uploads go straight to object storage.** The client asks for a presigned upload URL and uploads directly to S3/GCS, so API servers never carry gigabytes of audio. The API's role is to sign the URL and then confirm that the upload is decodable.
- **The queue absorbs bursts, and workers scale on queue depth** (for example KEDA on Kubernetes, or autoscaling on SQS queue depth). Each worker loads the model **once** and works on a limited number of jobs at a time, set by how many fit on its GPU or CPU. The bounded `ThreadPoolExecutor` in `api.py` is the single-process version of the same idea.
- **Long files are split across workers:** each chunk becomes its own task, and the job finishes when all of its chunks are done. A 2-hour file then finishes in roughly the time of one chunk, not 2 hours of sequential work.
- **Fairness and protection:** rate limits and quotas per tenant, separate priority queues (short interactive clips ahead of bulk batch jobs), and `429 Too Many Requests` with a `Retry-After` header when the queue is over its limit.
- **An `Idempotency-Key` header** means a client that retries the same upload gets the same job back, not a duplicate. A SHA-256 hash of the content can also deduplicate identical files.

### How would you store audio and transcripts?

| Data | Store | Why |
|---|---|---|
| Original audio | Object storage, `audio/{tenant}/{job_id}/original.{ext}` | Cheap, durable and immutable. It is kept so the job can be reprocessed with a better model later. |
| Job metadata | PostgreSQL `transcription_jobs` (id, tenant_id, status, audio_key, duration, language, model, attempts, error, idempotency_key UNIQUE, timestamps) | Transactional state that is easy to query |
| Results for each chunk | PostgreSQL `chunk_results` (job_id, chunk_index, status, segments JSONB), with primary key (job_id, chunk_index) | Checkpoints that make retries cheap and safe |
| Final transcript | JSON in object storage (`transcripts/{job_id}.json`) as the canonical copy, plus a `transcript_segments` table (job_id, idx, start_ms, end_ms, text, confidence) | Large documents live in blob storage, while the segment rows support search and filtering in SQL |
| Search | Postgres full-text search (tsvector); pgvector embeddings of segments for semantic search and RAG | Users can find the exact moment something was said, and jump to that timestamp |

- **Security and compliance:** encryption at rest (KMS) and in transit, buckets that are never public, access only through short-lived presigned URLs, and access scoped to each tenant. Audio is often personal data, so lifecycle rules move it to cold storage or delete it after the retention period. A `DELETE` endpoint covers right-to-erasure requests.
- **Versioning:** each transcript records the model and its version. Re-running a job with a newer model creates a new version instead of silently overwriting the old one.

### How do you retry or recover failed transcriptions?

- **Classify failures first.** *Permanent* failures, such as an undecodable file, an unsupported codec or a file that is too long, fail at once with a clear error, because retrying cannot help (this is already how the API treats `AudioDecodeError`). *Transient* failures, such as a worker crash, GPU out-of-memory, a storage timeout or a node being preempted, are retried.
- **Retries use exponential backoff with jitter and a cap** (for example 3 attempts). A message that runs out of attempts goes to a **dead-letter queue**, the job is marked `failed`, and an alert fires. Messages in the dead-letter queue can be replayed once the fault is fixed.
- **At-least-once delivery with idempotent workers.** A worker acknowledges a message only after its result is committed. If the worker dies, the message becomes visible again and another worker picks it up. Results are upserted by `(job_id, chunk_index)`, so processing a chunk twice is harmless.
- **Checkpoint by chunk.** On retry, only the chunks that are still missing are processed. A 3-hour file that fails at 2 h 50 m resumes there instead of starting over.
- **Heartbeats and a reaper.** Long jobs extend their lease on the message. A periodic reaper looks for jobs stuck in `processing` whose heartbeat has gone stale, and re-queues them.
- **Fallback:** after repeated failures, retry with a smaller model, on CPU, or with a hosted provider. The engine interface makes this a configuration change.
- **Observability:** metrics for queue depth, processing speed relative to real time, failure rate by failure type, and the p95 wait from upload to transcript. Logs are structured and tagged with `job_id`, and requests are traced across API → queue → worker.
- **Manual recovery:** `POST /v1/transcriptions/{id}/retry` for operators and for clients.

### How would you expose this as an API?

The asynchronous job pattern is implemented in [api.py](transcriber/api.py):

| Method & path | Purpose |
|---|---|
| `POST /v1/transcriptions` (multipart `file`, optional `language`) | Validates the upload, creates a job, returns `202` with the job ID |
| `GET /v1/transcriptions/{id}` | Status (`queued` / `processing` / `completed` / `failed`), `progress` from 0 to 1, the error, and the full transcript when done |
| `GET /v1/transcriptions/{id}?format=srt\|vtt\|txt` | The same transcript, rendered for downstream tools (returns `409` if it isn't finished) |
| `GET /health` | Liveness check, and which model is loaded |

Additions for production:
- **Asynchronous by default** because transcription takes time. Clients can either **poll** or register a **`callback_url` webhook**, signed with HMAC and retried with backoff. A **synchronous** endpoint is kept for short clips (under about 30 s) where users are waiting.
- **Upload options:** a presigned direct upload (`POST /v1/uploads`, then `POST /v1/transcriptions {upload_id}`) or `{audio_url}` for files that are already hosted.
- **Live progress and real-time use:** server-sent events (SSE) for job progress. Live microphone transcription would be a WebSocket endpoint using a streaming speech recognition model, which is a different design from batch.
- **Security:** OAuth2 client credentials or API keys exchanged for JWTs, with role-based access control (RBAC) and every resource scoped to its tenant.
- **Conventions:** versioned paths (`/v1`), an `Idempotency-Key` header, cursor pagination on `GET /v1/transcriptions?status=`, `DELETE /v1/transcriptions/{id}`, consistent error bodies, and rate-limit headers. FastAPI generates the **OpenAPI** spec, which can be used to generate client SDKs.
