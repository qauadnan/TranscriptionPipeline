"""Asynchronous HTTP API.

    POST /v1/transcriptions                 upload audio -> 202 + job id
    GET  /v1/transcriptions/{id}            job status, and the transcript once completed
    GET  /v1/transcriptions/{id}?format=srt transcript as srt | vtt | txt

Run: uvicorn transcriber.api:create_app --factory

Transcription can take longer than an HTTP request should stay open, so uploads
become jobs. This single-process version keeps jobs in memory and runs them on
a thread pool; the README describes the production version (queue + DB + object storage).
"""

import logging
import os
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse

from .audio import AudioDecodeError, probe
from .engine import TranscriptionEngine, WhisperEngine
from .formats import FORMATTERS, MEDIA_TYPES
from .pipeline import Transcript, transcribe_file

log = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "500")) * 1024 * 1024
_SAFE_SUFFIX = re.compile(r"\.[a-z0-9]{1,8}")


class JobStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class Job:
    id: str
    filename: str
    language: str | None
    duration: float
    status: JobStatus = JobStatus.QUEUED
    processed_seconds: float = 0.0
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    error: str | None = None
    result: Transcript | None = None

    def to_dict(self) -> dict:
        # The container's declared duration can differ slightly from what actually decodes.
        if self.status == JobStatus.COMPLETED:
            progress = 1.0
        elif self.duration:
            progress = round(min(self.processed_seconds / self.duration, 1), 3)
        else:
            progress = None
        return {
            "id": self.id,
            "status": self.status,
            "filename": self.filename,
            "duration": self.duration,
            "progress": progress,
            "created_at": self.created_at,
            "error": self.error,
            "result": self.result.to_dict() if self.result else None,
        }


class JobStore:
    """Thread-safe in-memory job table (stand-in for a database)."""

    def __init__(self):
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def add(self, job: Job) -> None:
        with self._lock:
            self._jobs[job.id] = job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def update(self, job_id: str, **changes) -> None:
        with self._lock:
            job = self._jobs[job_id]
            for key, value in changes.items():
                setattr(job, key, value)


def create_app(
    engine: TranscriptionEngine | None = None,
    *,
    workers: int | None = None,
    data_dir: Path | None = None,
) -> FastAPI:
    workers = workers or int(os.getenv("WORKERS", "1"))
    engine = engine or WhisperEngine(os.getenv("WHISPER_MODEL", "base"), num_workers=workers)
    upload_dir = (data_dir or Path(os.getenv("DATA_DIR", "data"))) / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)

    jobs = JobStore()
    # Bounded pool = backpressure: extra uploads wait in the queue instead of
    # oversubscribing the CPU/GPU running the model.
    executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="transcribe")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        executor.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(title="Transcription Service", version="1.0.0", lifespan=lifespan)

    def run_job(job_id: str, path: Path, language: str | None, filename: str) -> None:
        jobs.update(job_id, status=JobStatus.PROCESSING)
        try:
            transcript = transcribe_file(
                path,
                engine,
                language=language,
                on_progress=lambda done: jobs.update(job_id, processed_seconds=done),
            )
        except AudioDecodeError as exc:
            jobs.update(job_id, status=JobStatus.FAILED, error=str(exc))
        except Exception:
            log.exception("transcription job %s failed", job_id)
            jobs.update(job_id, status=JobStatus.FAILED, error="Internal error during transcription")
        else:
            transcript.source = filename  # the client's name, not our internal storage key
            jobs.update(job_id, status=JobStatus.COMPLETED, result=transcript)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "model": engine.name}

    @app.post("/v1/transcriptions", status_code=202)
    async def create_transcription(file: UploadFile, language: str | None = Form(None)) -> dict:
        job_id = uuid.uuid4().hex
        suffix = Path(file.filename or "").suffix.lower()
        path = upload_dir / f"{job_id}{suffix if _SAFE_SUFFIX.fullmatch(suffix) else ''}"

        size, too_large = 0, False
        with path.open("wb") as out:
            while block := await file.read(1024 * 1024):
                size += len(block)
                if size > MAX_UPLOAD_BYTES:
                    too_large = True
                    break
                out.write(block)
        if too_large:
            path.unlink(missing_ok=True)
            raise HTTPException(413, f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit")

        # Reject undecodable files now, rather than accepting them and failing later.
        try:
            duration = await run_in_threadpool(probe, path)
        except AudioDecodeError as exc:
            path.unlink(missing_ok=True)
            raise HTTPException(415, str(exc)) from exc

        job = Job(id=job_id, filename=file.filename or path.name, language=language, duration=round(duration, 3))
        jobs.add(job)
        executor.submit(run_job, job_id, path, language, job.filename)
        return job.to_dict()

    @app.get("/v1/transcriptions/{job_id}", response_model=None)
    def get_transcription(
        job_id: str,
        fmt: str = Query("json", alias="format", pattern="^(json|srt|vtt|txt)$"),
    ) -> dict | PlainTextResponse:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "Transcription not found")
        if fmt == "json":
            return job.to_dict()
        if job.status != JobStatus.COMPLETED:
            raise HTTPException(409, f"Transcription is {job.status}, not completed")
        return PlainTextResponse(FORMATTERS[fmt](job.result), media_type=MEDIA_TYPES[fmt])

    return app
