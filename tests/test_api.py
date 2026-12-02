import time

import pytest
from fastapi.testclient import TestClient

from transcriber.api import create_app

from .conftest import tone, write_audio


@pytest.fixture
def client(tmp_path, engine):
    with TestClient(create_app(engine, data_dir=tmp_path)) as c:
        yield c


def wait_for(client, job_id, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/v1/transcriptions/{job_id}").json()
        if job["status"] in ("completed", "failed"):
            return job
        time.sleep(0.05)
    raise TimeoutError(job_id)


def test_upload_then_fetch_transcript(client, tmp_path):
    path = write_audio(tmp_path / "speech.mp3", tone(4))

    resp = client.post("/v1/transcriptions", files={"file": ("speech.mp3", path.read_bytes(), "audio/mpeg")})
    assert resp.status_code == 202
    created = resp.json()
    assert created["status"] in ("queued", "processing", "completed")

    job = wait_for(client, created["id"])
    assert job["status"] == "completed"
    assert job["progress"] == 1
    assert job["result"]["source"] == "speech.mp3"
    assert job["result"]["segments"][0]["text"] == "chunk 0"

    srt = client.get(f"/v1/transcriptions/{created['id']}", params={"format": "srt"})
    assert srt.status_code == 200
    assert srt.text.startswith("1\n00:00:00,000 --> ")


def test_non_audio_upload_is_rejected(client):
    resp = client.post("/v1/transcriptions", files={"file": ("x.wav", b"definitely not audio", "audio/wav")})
    assert resp.status_code == 415
    assert "uploads" not in resp.json()["detail"]  # no server paths in errors


def test_unknown_job_is_404(client):
    assert client.get("/v1/transcriptions/does-not-exist").status_code == 404
