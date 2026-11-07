from __future__ import annotations

import asyncio
import uuid

import pytest
from bullmq import Queue, Worker
from redis.asyncio import from_url

from app.infrastructure.queue.groq_limiter import GroqRateLimited, _keys, cooldown, reserve


@pytest.fixture
def redis_url(monkeypatch):
    url = "redis://localhost:6379/0"

    async def available():
        client = from_url(url)
        try:
            await client.ping()
        finally:
            await client.aclose()

    try:
        asyncio.run(available())
    except Exception:
        pytest.skip("Docker Redis is not available")
    monkeypatch.setenv("REDIS_URL", url)
    return url


def test_atomic_global_reservation_and_cooldown(redis_url, monkeypatch):
    monkeypatch.setenv("JD_GROQ_RPM", "2")
    monkeypatch.setenv("JD_GROQ_TPM", "1000")
    monkeypatch.setenv("JD_GROQ_RPD", "10")
    model = f"test-{uuid.uuid4().hex}"

    async def scenario():
        results = await asyncio.gather(
            *(reserve(model, "prompt", 100) for _ in range(5)), return_exceptions=True,
        )
        assert sum(result is None for result in results) == 2
        assert sum(isinstance(result, GroqRateLimited) for result in results) == 3
        limited = await cooldown(model, {"retry-after": "73"}, "rate limit")
        assert limited.wait_seconds == 74
        with pytest.raises(GroqRateLimited) as exc:
            await reserve(model, "prompt", 100)
        assert exc.value.wait_seconds >= 70
        client = from_url(redis_url)
        try:
            await client.delete(*_keys(model))
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_bullmq_worker_consumes_persistent_job(redis_url):
    queue_name = f"jd-test-{uuid.uuid4().hex}"

    async def scenario():
        received = asyncio.Event()

        async def process(job, token):
            assert job.data["job_id"] == "jd_test"
            received.set()

        queue = Queue(queue_name, {"connection": redis_url})
        worker = Worker(queue_name, process, {"connection": redis_url, "autorun": False})
        try:
            await queue.add("generate", {"job_id": "jd_test"}, {"jobId": "jd_test"})
            task = asyncio.create_task(worker.run())
            await asyncio.wait_for(received.wait(), 10)
        finally:
            await worker.close()
            await queue.obliterate({"force": True})
            await queue.close()
            if "task" in locals():
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_daily_quota_cools_down_until_reset(redis_url):
    model = f"test-{uuid.uuid4().hex}"

    async def scenario():
        limited = await cooldown(
            model,
            {"retry-after": "1", "x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "2h3m"},
            "daily quota exceeded",
        )
        assert limited.daily
        assert limited.wait_seconds >= 7380
        with pytest.raises(GroqRateLimited) as exc:
            await reserve(model, "prompt", 100)
        assert exc.value.wait_seconds >= 7300
        client = from_url(redis_url)
        try:
            await client.delete(*_keys(model))
        finally:
            await client.aclose()

    asyncio.run(scenario())