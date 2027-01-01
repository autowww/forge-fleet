"""Mercury completion jobs store the result and not the caller bearer."""

from __future__ import annotations

import io
import json
import sys
import threading
import time
import urllib.error
from email.message import Message
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "forge-auth-gate"))

from completion_jobs import CompletionJobs, job_id_from_path


class _Body:
    def __init__(self, payload: dict) -> None:
        self.raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self.raw

    def __enter__(self) -> "_Body":
        return self

    def __exit__(self, *args: object) -> bool:
        return False


def test_job_id_path() -> None:
    assert job_id_from_path("/api/forge/completions") == ""
    assert job_id_from_path("/api/forge/completions/abcdefgh") == "abcdefgh"
    assert job_id_from_path("/api/forge/completions/no") is None


def test_finished_job_omits_the_bearer(tmp_path: Path) -> None:
    def opener(request, timeout):
        assert timeout == 8 * 3600
        return _Body({"model": "gemini-thinking", "choices": [{"message": {"content": "pong"}}]})

    jobs = CompletionJobs(tmp_path, "http://127.0.0.1:19808", opener=opener, spawn=False)
    record = jobs.start("Bearer secret-token", b"{}")
    assert record["status"] == "done"
    assert record["content"] == "pong"
    assert record["model"] == "gemini-thinking"
    saved = next(tmp_path.glob("*.json")).read_text(encoding="utf-8")
    assert "secret-token" not in saved


def test_limit_is_a_finished_job(tmp_path: Path) -> None:
    headers = Message()
    headers["Retry-After"] = "120"

    def opener(request, timeout):
        raise urllib.error.HTTPError(
            "http://upstream",
            429,
            "limit",
            headers,
            io.BytesIO(b"usage_limit retry_after=120"),
        )

    jobs = CompletionJobs(tmp_path, "http://127.0.0.1:19808", opener=opener, spawn=False)
    record = jobs.start("Bearer secret-token", b"{}")
    assert record["status"] == "limited"
    assert record["retry_after"] == 120
    assert "secret-token" not in next(tmp_path.glob("*.json")).read_text(encoding="utf-8")


def test_sixth_job_stays_queued_until_a_slot_frees(tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()
    active = {"n": 0, "max": 0}
    lock = threading.Lock()

    def opener(request, timeout):
        with lock:
            active["n"] += 1
            active["max"] = max(active["max"], active["n"])
        started.set()
        release.wait(2)
        with lock:
            active["n"] -= 1
        return _Body({"model": "gemini-thinking", "choices": [{"message": {"content": "pong"}}]})

    from completion_jobs import UpstreamSlots

    slots = UpstreamSlots(5)
    jobs = CompletionJobs(tmp_path, "http://127.0.0.1:19808", opener=opener, spawn=True, slots=slots)
    records = [jobs.start("Bearer secret-token", b"{}") for _ in range(6)]
    assert started.wait(1)
    time.sleep(0.1)
    statuses = [str((jobs.read(row["id"]) or {}).get("status") or "") for row in records]
    assert statuses.count("running") == 5
    assert statuses.count("queued") == 1
    assert active["max"] == 5
    release.set()
    deadline = time.time() + 2
    while time.time() < deadline:
        if all(str((jobs.read(row["id"]) or {}).get("status") or "") == "done" for row in records):
            break
        time.sleep(0.05)
    assert all(str((jobs.read(row["id"]) or {}).get("status") or "") == "done" for row in records)


def test_consume_deletes_a_finished_job(tmp_path: Path) -> None:
    job_id = "abcdefghijklmnop"
    (tmp_path / f"{job_id}.json").write_text(
        json.dumps({"id": job_id, "status": "done", "content": "answer", "created": time.time()}),
        encoding="utf-8",
    )
    jobs = CompletionJobs(tmp_path, "http://127.0.0.1:19808", spawn=False)
    record = jobs.consume(job_id)
    assert record is not None
    assert record["content"] == "answer"
    assert not (tmp_path / f"{job_id}.json").exists()
