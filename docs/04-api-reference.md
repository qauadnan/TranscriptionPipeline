# API reference

[← Design decisions](03-design-decisions.md) · [README](../README.md) · Next: [System design →](05-system-design.md)

This page describes the HTTP API in [transcriber/api.py](../transcriber/api.py): its endpoints, how a job moves through its states, and what is planned for production.

Start it with:

```bash
uvicorn transcriber.api:create_app --factory
```

FastAPI serves interactive OpenAPI docs at `http://127.0.0.1:8000/docs`.

## Why the API is asynchronous

Transcription can take longer than an HTTP request should stay open, so each upload becomes a **job**. The upload returns `202 Accepted` with a job ID straight away, and the client polls for the result.

```mermaid
sequenceDiagram
    autonumber
    actor Client
    participant API as FastAPI
    participant Disk as DATA_DIR/uploads
    participant Store as JobStore (in memory)
    participant Pool as ThreadPoolExecutor (WORKERS)
    participant Pipe as transcribe_file()

    Client->>API: POST /v1/transcriptions (file, language?)
    API->>Disk: stream upload in 1 MB blocks
    alt larger than MAX_UPLOAD_MB
        API-->>Client: 413 File exceeds limit
    end
    API->>API: probe(file): decode first audio frame
    alt not decodable audio
        API->>Disk: delete file
        API-->>Client: 415 Unsupported or corrupt audio file
    end
    API->>Store: add Job (status = queued)
    API->>Pool: submit run_job
    API-->>Client: 202 {id, status: "queued", ...}

    Pool->>Store: status = processing
    Pool->>Pipe: transcribe_file(path, engine, language)
    loop every chunk
        Pipe-->>Store: processed_seconds (progress)
    end
    Pipe-->>Pool: Transcript
    Pool->>Store: status = completed, result

    loop until completed or failed
        Client->>API: GET /v1/transcriptions/{id}
        API->>Store: get job
        API-->>Client: 200 {status, progress, result?}
    end
    Client->>API: GET /v1/transcriptions/{id}?format=srt
    API-->>Client: 200 SRT text
```

## Job lifecycle

```mermaid
stateDiagram-v2
    [*] --> queued: POST accepted (202)
    queued --> processing: a worker thread picks it up
    processing --> completed: transcript ready
    processing --> failed: AudioDecodeError, message returned to client
    processing --> failed: any other error, generic message
    completed --> [*]
    failed --> [*]
```

`progress` is `processed_seconds / duration` (0 to 1) while processing, and always `1.0` once completed. It is `null` if the file's duration is unknown.

## Endpoints

| Method & path | Purpose |
|---|---|
| `POST /v1/transcriptions` (multipart `file`, optional `language`) | Validates the upload, creates a job, returns `202` with the job |
| `GET /v1/transcriptions/{id}` | Status (`queued` / `processing` / `completed` / `failed`), `progress` from 0 to 1, the error, and the full transcript when done |
| `GET /v1/transcriptions/{id}?format=srt\|vtt\|txt` | The same transcript, rendered for downstream tools |
| `GET /health` | Liveness check, and which model is loaded |

### `POST /v1/transcriptions`

```bash
curl -F "file=@samples/sample.wav" -F "language=en" http://127.0.0.1:8000/v1/transcriptions
```

Response `202`:

```json
{
  "id": "3f2a...",
  "status": "queued",
  "filename": "sample.wav",
  "duration": 25.455,
  "progress": 0.0,
  "created_at": "2026-12-03T10:00:00+00:00",
  "error": null,
  "result": null
}
```

### `GET /v1/transcriptions/{id}`

Returns the same job object. When `status` is `completed`, `result` holds the full transcript (see [example output](01-getting-started.md#example-output)).

### Status codes

| Code | When |
|---|---|
| `202` | Upload accepted and queued |
| `200` | Job found |
| `404` | No job with that ID |
| `409` | `format` is `srt`, `vtt` or `txt` but the job isn't completed yet |
| `413` | Upload is larger than `MAX_UPLOAD_MB` |
| `415` | Upload isn't decodable audio, is corrupt, or has no audio track |
| `422` | Invalid request, for example an unknown `format` |

```mermaid
flowchart TD
    G["GET /v1/transcriptions/{id}?format=…"] --> F{"Job exists?"}
    F -- no --> N404["404 Not found"]
    F -- yes --> J{"format = json?"}
    J -- yes --> OK["200 job object"]
    J -- no --> C{"status = completed?"}
    C -- no --> N409["409 Not completed"]
    C -- yes --> R["200 SRT / VTT / TXT"]
```

## Concurrency in a single process

A bounded `ThreadPoolExecutor` with `WORKERS` threads runs the jobs. Extra uploads wait in its queue instead of overloading the CPU or GPU that runs the model. This is the single-process version of the queue and worker pool in the [System design](05-system-design.md).

## Additions for production

- **Asynchronous by default** because transcription takes time. Clients can either **poll** or register a **`callback_url` webhook**, signed with HMAC and retried with backoff. A **synchronous** endpoint is kept for short clips (under about 30 s) where users are waiting.
- **Upload options:** a presigned direct upload (`POST /v1/uploads`, then `POST /v1/transcriptions {upload_id}`) or `{audio_url}` for files that are already hosted.
- **Live progress and real-time use:** server-sent events (SSE) for job progress. Live microphone transcription would be a WebSocket endpoint using a streaming speech recognition model, which is a different design from batch.
- **Security:** OAuth2 client credentials or API keys exchanged for JWTs, with role-based access control (RBAC) and every resource scoped to its tenant.
- **Conventions:** versioned paths (`/v1`), an `Idempotency-Key` header, cursor pagination on `GET /v1/transcriptions?status=`, `DELETE /v1/transcriptions/{id}`, `POST /v1/transcriptions/{id}/retry`, consistent error bodies, and rate-limit headers. FastAPI generates the **OpenAPI** spec, which can be used to generate client SDKs.

```mermaid
sequenceDiagram
    autonumber
    actor Client
    participant API
    participant S3 as Object storage
    participant Q as Queue
    participant W as Workers

    Client->>API: POST /v1/uploads
    API-->>Client: presigned PUT URL + upload_id
    Client->>S3: PUT audio (direct, not through API)
    Client->>API: POST /v1/transcriptions {upload_id, callback_url}<br/>Idempotency-Key: abc
    API->>S3: validate audio is decodable
    API->>Q: enqueue chunk tasks
    API-->>Client: 202 {id}
    Q->>W: chunk tasks
    W->>S3: write transcript
    alt webhook registered
        W-->>Client: POST callback_url (HMAC-signed)
    else polling or SSE
        Client->>API: GET /v1/transcriptions/{id}
        API-->>Client: status, progress, result
    end
```
