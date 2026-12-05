from __future__ import annotations

import asyncio
import logging
import os

from bullmq import Queue, Worker

from .bootstrap import build_services
from .infrastructure.queue.jd_bullmq import QUEUE_NAME, connection_options, enqueue_jd_job
from .infrastructure.queue.groq_limiter import GroqRateLimited
from .domain.jd_interview import JDJobStatus
from .infrastructure.persistence.models.jd_interview import JDGenerationJob
from .presentation.api.routers.jd_interview import process_jd_job, _get_or_create_orchestrator


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def create_jd_worker(services) -> Worker:
    async def process(job, token) -> None:
        job_id = job.data["job_id"]
        try:
            await process_jd_job(services, job_id)
        except GroqRateLimited as exc:
            orchestrator = _get_or_create_orchestrator(services)
            if orchestrator.queue_manager.is_cancelled(job_id):
                return
            with services.session_factory() as session:
                record = session.get(JDGenerationJob, job_id)
                if record is None or record.status == JDJobStatus.CANCELLED.value:
                    return
                retry_number = int((record.request_payload or {}).get("rate_limit_retries", 0)) + 1
                progress = record.progress_pct
            delay = min(86400, max(exc.wait_seconds, min(3600, 2 ** min(retry_number, 10))))
            await enqueue_jd_job(job_id, delay_seconds=delay, retry_number=retry_number)
            with services.session_factory() as session:
                record = session.get(JDGenerationJob, job_id)
                if record is not None:
                    payload = dict(record.request_payload or {})
                    payload["rate_limit_retries"] = retry_number
                    record.request_payload = payload
                    session.commit()
            try:
                orchestrator._persist_job_state(
                    job_id, JDJobStatus.PAUSED_QUOTA if exc.daily else JDJobStatus.WAITING_RATE_LIMIT,
                    f"AI đang giới hạn lượt gọi; tự tiếp tục sau {delay}s", progress,
                )
            except Exception:
                pass

    return Worker(QUEUE_NAME, process, {"connection": connection_options(), "concurrency": 2, "autorun": False})


async def main() -> None:
    services = build_services()
    queue = Queue(QUEUE_NAME, {"connection": connection_options()})
    await queue.setGlobalConcurrency(int(os.environ.get("JD_WORKER_CONCURRENCY", "2")))
    await queue.close()
    worker = create_jd_worker(services)
    try:
        await worker.run()
    finally:
        await worker.close()


if __name__ == "__main__":
    asyncio.run(main())
