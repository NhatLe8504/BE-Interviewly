from __future__ import annotations

import os
from urllib.parse import urlparse

from bullmq import Queue


QUEUE_NAME = "interviewly-jd-generation"


def connection_options() -> dict:
    parsed = urlparse(os.environ.get("REDIS_URL", "redis://localhost:6379/0"))
    return {
        "host": parsed.hostname or "localhost",
        "port": parsed.port or 6379,
        "db": int((parsed.path or "/0").lstrip("/") or 0),
        **({"password": parsed.password} if parsed.password else {}),
    }


async def enqueue_jd_job(job_id: str, delay_seconds: int = 0, retry_number: int = 0) -> None:
    queue = Queue(QUEUE_NAME, {"connection": connection_options()})
    try:
        await queue.add("generate", {"job_id": job_id}, {"jobId": f"{job_id}-retry-{retry_number}" if retry_number else job_id, "delay": delay_seconds * 1000, "removeOnComplete": True, "attempts": 3, "backoff": {"type": "exponential", "delay": 5000}})
    finally:
        await queue.close()


async def remove_jd_job(job_id: str) -> None:
    queue = Queue(QUEUE_NAME, {"connection": connection_options()})
    try:
        candidates = [job_id] + [f"{job_id}-retry-{i}" for i in range(1, 15)]
        for bull_id in candidates:
            try:
                job = await queue.getJob(bull_id)
                if job is not None:
                    await job.remove()
            except Exception:
                pass
    finally:
        await queue.close()
