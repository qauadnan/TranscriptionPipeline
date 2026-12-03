# System design (not implemented)

[← API reference](04-api-reference.md) · [README](../README.md)

This page describes how the service would go from a single process to production. It keeps the same [pipeline](02-transcription-pipeline.md) and the same engine interface. **None of this is built yet.**

## Architecture

```mermaid
flowchart TB
    C(["Client"])

    subgraph Edge["API tier: stateless, autoscaled"]
        API["Transcription API<br/>auth · validate · enqueue"]
    end

    subgraph Messaging["Messaging"]
        Q[["Queue<br/>SQS / RabbitMQ / Redis Streams"]]
        DLQ[["Dead-letter queue"]]
    end

    subgraph Compute["Compute"]
        W["Worker pool × N<br/>GPU/CPU · model loaded once<br/>autoscaled on queue depth"]
    end

    subgraph Storage["Storage"]
        S3[("Object storage<br/>S3 / GCS / Blob<br/>audio + transcripts")]
        PG[("PostgreSQL<br/>jobs · chunk results ·<br/>segments · search")]
    end

    AL["Alerts / on-call"]

    C -- "1 · request upload URL" --> API
    C -- "2 · PUT audio (presigned)" --> S3
    API -- "create job row" --> PG
    API -- "3 · validate, enqueue chunk tasks" --> Q
    Q -- "chunk tasks" --> W
    Q -- "attempts exhausted" --> DLQ --> AL
    W -- "read audio · write transcript" --> S3
    W -- "write chunk results" --> PG
    API -. "4 · webhook, or poll<br/>GET /v1/transcriptions/{id}" .-> C
```

## End-to-end workflow

```mermaid
sequenceDiagram
    autonumber
    actor Client
    participant API as API (stateless)
    participant PG as PostgreSQL
    participant S3 as Object storage
    participant Q as Queue
    participant W as Workers

    Client->>API: POST /v1/uploads (Idempotency-Key)
    API->>PG: insert job (status = awaiting_upload)
    API-->>Client: presigned PUT URL
    Client->>S3: PUT audio/{tenant}/{job_id}/original.ext
    Client->>API: POST /v1/transcriptions {upload_id}
    API->>S3: probe: decode first frame
    alt not decodable (permanent)
        API->>PG: status = failed
        API-->>Client: 415
    else valid
        API->>Q: enqueue one task per chunk
        API->>PG: status = queued
        API-->>Client: 202 {id}
    end
    par chunks fanned out across workers
        Q->>W: chunk 0
        W->>S3: read chunk 0 audio range
        W->>PG: upsert chunk_results (job_id, 0)
    and
        Q->>W: chunk 1 … N
        W->>PG: upsert chunk_results (job_id, i)
    end
    W->>PG: all chunks done?
    W->>S3: write transcripts/{job_id}.json
    W->>PG: insert transcript_segments, status = completed
    W-->>Client: webhook (HMAC-signed), or client polls
```

## How would you handle concurrent uploads?

- **Separate accepting uploads from transcribing them.** The API tier is stateless and does only cheap work: authenticate, validate, create a job record, put a message on the queue, and return `202 Accepted`. Transcription is CPU- or GPU-heavy and runs on a separate pool of workers. A spike in uploads therefore never slows the API down.
- **Large uploads go straight to object storage.** The client asks for a presigned upload URL and uploads directly to S3/GCS, so API servers never carry gigabytes of audio. The API's role is to sign the URL and then confirm that the upload is decodable.
- **The queue absorbs bursts, and workers scale on queue depth** (for example KEDA on Kubernetes, or autoscaling on SQS queue depth). Each worker loads the model **once** and works on a limited number of jobs at a time, set by how many fit on its GPU or CPU. The bounded `ThreadPoolExecutor` in `api.py` is the single-process version of the same idea.
- **Long files are split across workers:** each chunk becomes its own task, and the job finishes when all of its chunks are done. A 2-hour file then finishes in roughly the time of one chunk, not 2 hours of sequential work.
- **Fairness and protection:** rate limits and quotas per tenant, separate priority queues (short interactive clips ahead of bulk batch jobs), and `429 Too Many Requests` with a `Retry-After` header when the queue is over its limit.
- **An `Idempotency-Key` header** means a client that retries the same upload gets the same job back, not a duplicate. A SHA-256 hash of the content can also deduplicate identical files.

```mermaid
flowchart LR
    U1(["Tenant A uploads"]) --> RL{"Rate limit /<br/>quota OK?"}
    U2(["Tenant B uploads"]) --> RL
    RL -- no --> R429["429 + Retry-After"]
    RL -- yes --> IK{"Idempotency-Key<br/>seen before?"}
    IK -- yes --> SAME["Return existing job"]
    IK -- no --> PR{"Short clip?"}
    PR -- yes --> HQ[["High-priority queue"]]
    PR -- no --> BQ[["Batch queue"]]
    HQ --> WK["Workers<br/>scale on queue depth"]
    BQ --> WK
```

```mermaid
flowchart LR
    F["2-hour file"] --> SPL["Split into 24 × 5-min chunks"]
    SPL --> T0["task 0"] & T1["task 1"] & T2["…"] & T23["task 23"]
    T0 --> WA["Worker A"]
    T1 --> WB["Worker B"]
    T2 --> WC["Worker …"]
    T23 --> WD["Worker N"]
    WA & WB & WC & WD --> MRG["Merge segments in order<br/>when all chunks are done"]
    MRG --> DONE(["Job completed<br/>≈ time of one chunk"])
```

## How would you store audio and transcripts?

| Data | Store | Why |
|---|---|---|
| Original audio | Object storage, `audio/{tenant}/{job_id}/original.{ext}` | Cheap, durable and immutable. It is kept so the job can be reprocessed with a better model later. |
| Job metadata | PostgreSQL `transcription_jobs` | Transactional state that is easy to query |
| Results for each chunk | PostgreSQL `chunk_results`, primary key (job_id, chunk_index) | Checkpoints that make retries cheap and safe |
| Final transcript | JSON in object storage (`transcripts/{job_id}.json`) as the canonical copy, plus a `transcript_segments` table | Large documents live in blob storage, while the segment rows support search and filtering in SQL |
| Search | Postgres full-text search (tsvector); pgvector embeddings of segments for semantic search and RAG | Users can find the exact moment something was said, and jump to that timestamp |

```mermaid
erDiagram
    TRANSCRIPTION_JOBS ||--o{ CHUNK_RESULTS : "checkpointed as"
    TRANSCRIPTION_JOBS ||--o{ TRANSCRIPT_SEGMENTS : "produces"
    TRANSCRIPTION_JOBS {
        uuid id PK
        uuid tenant_id
        text status
        text audio_key "object storage key"
        float duration
        text language
        text model "model + version"
        int attempts
        text error
        text idempotency_key UK
        timestamptz created_at
        timestamptz updated_at
    }
    CHUNK_RESULTS {
        uuid job_id PK, FK
        int chunk_index PK
        text status
        jsonb segments
    }
    TRANSCRIPT_SEGMENTS {
        uuid job_id FK
        int idx
        int start_ms
        int end_ms
        text text
        float confidence
        tsvector search "full-text"
        vector embedding "pgvector"
    }
```

- **Security and compliance:** encryption at rest (KMS) and in transit, buckets that are never public, access only through short-lived presigned URLs, and access scoped to each tenant. Audio is often personal data, so lifecycle rules move it to cold storage or delete it after the retention period. A `DELETE` endpoint covers right-to-erasure requests.
- **Versioning:** each transcript records the model and its version. Re-running a job with a newer model creates a new version instead of silently overwriting the old one.

```mermaid
flowchart LR
    UP["Audio uploaded"] --> HOT[("Hot storage")]
    HOT -- "after N days" --> COLD[("Cold storage")]
    COLD -- "retention period ends" --> DEL["Deleted"]
    HOT -- "DELETE /v1/transcriptions/{id}<br/>right to erasure" --> DEL
    COLD -- "right to erasure" --> DEL
```

## How do you retry or recover failed transcriptions?

- **Classify failures first.** *Permanent* failures, such as an undecodable file, an unsupported codec or a file that is too long, fail at once with a clear error, because retrying cannot help (this is already how the API treats `AudioDecodeError`). *Transient* failures, such as a worker crash, GPU out-of-memory, a storage timeout or a node being preempted, are retried.
- **Retries use exponential backoff with jitter and a cap** (for example 3 attempts). A message that runs out of attempts goes to a **dead-letter queue**, the job is marked `failed`, and an alert fires. Messages in the dead-letter queue can be replayed once the fault is fixed.
- **At-least-once delivery with idempotent workers.** A worker acknowledges a message only after its result is committed. If the worker dies, the message becomes visible again and another worker picks it up. Results are upserted by `(job_id, chunk_index)`, so processing a chunk twice is harmless.
- **Checkpoint by chunk.** On retry, only the chunks that are still missing are processed. A 3-hour file that fails at 2 h 50 m resumes there instead of starting over.
- **Heartbeats and a reaper.** Long jobs extend their lease on the message. A periodic reaper looks for jobs stuck in `processing` whose heartbeat has gone stale, and re-queues them.
- **Fallback:** after repeated failures, retry with a smaller model, on CPU, or with a hosted provider. The engine interface makes this a configuration change.
- **Observability:** metrics for queue depth, processing speed relative to real time, failure rate by failure type, and the p95 wait from upload to transcript. Logs are structured and tagged with `job_id`, and requests are traced across API → queue → worker.
- **Manual recovery:** `POST /v1/transcriptions/{id}/retry` for operators and for clients.

```mermaid
flowchart TD
    M[/"Worker receives chunk task"/] --> DONE{"chunk_results row<br/>already done?"}
    DONE -- yes --> ACK["Ack message<br/>(idempotent skip)"]
    DONE -- no --> RUN["Transcribe chunk<br/>(heartbeat extends lease)"]
    RUN --> OK{"Success?"}
    OK -- yes --> UPS["Upsert chunk_results<br/>(job_id, chunk_index)"]
    UPS --> ACK2["Ack message"]
    ACK2 --> ALL{"All chunks done?"}
    ALL -- yes --> FIN["Merge, write transcript,<br/>status = completed"]
    ALL -- no --> WAIT(["Wait for other chunks"])
    OK -- no --> KIND{"Failure type?"}
    KIND -- "permanent<br/>(AudioDecodeError, unsupported codec, too long)" --> FAIL["status = failed<br/>clear error, no retry"]
    KIND -- "transient<br/>(crash, GPU OOM, timeout, preemption)" --> ATT{"attempts < 3?"}
    ATT -- yes --> BO["Requeue with exponential<br/>backoff + jitter"]
    BO --> M
    ATT -- no --> FB{"Fallback available?<br/>smaller model / CPU / hosted"}
    FB -- yes --> M
    FB -- no --> DLQ[["Dead-letter queue"]]
    DLQ --> ALERT["status = failed, alert fires"]
    ALERT -. "fault fixed: replay<br/>or POST …/retry" .-> M
```

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> processing: worker leases task
    processing --> completed: all chunks done
    processing --> retrying: transient failure
    retrying --> processing: backoff elapsed
    retrying --> failed: attempts exhausted → DLQ
    processing --> failed: permanent failure
    processing --> queued: heartbeat stale → reaper re-queues
    failed --> queued: manual retry / DLQ replay
    completed --> [*]
```

```mermaid
flowchart LR
    subgraph Signals
        Q["Queue depth"]
        RT["Speed vs real time"]
        FR["Failure rate by type"]
        P95["p95 upload → transcript"]
    end
    Signals --> DASH["Dashboards"]
    Signals --> AL["Alerts"]
    LOGS["Structured logs<br/>tagged with job_id"] --> DASH
    TR["Traces<br/>API → queue → worker"] --> DASH
```
