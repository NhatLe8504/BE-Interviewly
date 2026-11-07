from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
import time
from fastapi.middleware.cors import CORSMiddleware
from .infrastructure.logging.server_log_store import global_server_log_store

from .application.container import ServiceContainer
from .bootstrap import build_services
from .config import API_DESCRIPTION, API_TITLE, API_VERSION
from .infrastructure.database import check_database
from .infrastructure.persistence.seed import seed_default_data
from .infrastructure.redis_client import check_redis
from .presentation.api.error_handlers import register_error_handlers
from .presentation.api.routers import admin as admin_router
from .presentation.api.routers import analytics as analytics_router
from .presentation.api.routers import auth as auth_router
from .presentation.api.routers import billing as billing_router
from .presentation.api.routers import catalog as catalog_router
from .presentation.api.routers import evaluation as evaluation_router
from .presentation.api.routers import interview as interview_router
from .presentation.api.routers import profile as profile_router
from .presentation.api.routers import report as report_router
from .presentation.api.routers import upload as upload_router
from .presentation.api.routers import voice_ws as voice_router
from .presentation.api.routers import onboarding as onboarding_router
from .presentation.api.routers import jd_interview as jd_interview_router
from .presentation.api.routers import jobs as jobs_router
from .presentation.api.routers import cv as cv_router
from .presentation.api.routers import course as course_router



def export_openapi(app: FastAPI) -> Path:
    out = Path(__file__).resolve().parents[1] / "docs" / "openapi.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(jsonable_encoder(app.openapi()), indent=2, ensure_ascii=False) + chr(10),
        encoding="utf-8",
    )
    return out


@asynccontextmanager
async def lifespan(app: FastAPI):
    container: ServiceContainer = app.state.services
    if container.auth_service and hasattr(container.auth_service, "hasher"):
        try:
            seed_default_data(container.session_factory, container.auth_service.hasher)
        except Exception:
            pass
    try:
        from .config import cleanup_stale_audio_files
        cleanup_stale_audio_files(max_age_seconds=86400, session_factory=container.session_factory)
    except Exception:
        pass
    try:
        export_openapi(app)
    except Exception:
        pass
    from datetime import datetime, timedelta, timezone
    from .domain.jd_interview import JDJobStatus
    from .infrastructure.persistence.models.jd_interview import JDGenerationJob
    from .presentation.api.routers.jd_interview import schedule_jd_job
    async def recover_jd_jobs():
        while True:
            try:
                with container.session_factory() as session:
                    pending_jd_ids = list(session.query(JDGenerationJob.job_id).filter(
                        JDGenerationJob.request_payload.is_not(None),
                        JDGenerationJob.status.in_([
                            JDJobStatus.PENDING.value, JDJobStatus.INGESTING.value,
                            JDJobStatus.NORMALIZED.value, JDJobStatus.ANALYZING.value,
                            JDJobStatus.PLANNING.value, JDJobStatus.GENERATING.value,
                            JDJobStatus.VALIDATING.value, JDJobStatus.RETRYING.value,
                        ]),
                        JDGenerationJob.updated_at >= datetime.now(timezone.utc) - timedelta(minutes=5),
                    ).all())
                for (job_id,) in pending_jd_ids:
                    await schedule_jd_job(container, job_id)
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                break
            except Exception:
                await asyncio.sleep(30)

    jd_recovery_task = asyncio.create_task(recover_jd_jobs())
    from .infrastructure.persistence.models.cv import CvGenerationJob
    from .presentation.api.routers.cv import schedule_cv_job

    async def recover_cv_jobs():
        while True:
            try:
                with container.session_factory() as session:
                    pending_ids = session.query(CvGenerationJob.job_id).filter(
                        CvGenerationJob.status.in_(("PREPARING", "GENERATING"))
                    ).all()
                for (job_id,) in pending_ids:
                    schedule_cv_job(container, job_id)
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                break
            except Exception:
                await asyncio.sleep(30)

    cv_recovery_task = asyncio.create_task(recover_cv_jobs())
    if getattr(container, "job_worker", None):
        container.job_worker.start_background_scheduler()

    async def _periodic_audio_cleanup():
        while True:
            try:
                await asyncio.sleep(1800)
                from .config import cleanup_stale_audio_files
                cleanup_stale_audio_files(session_factory=container.session_factory)
            except asyncio.CancelledError:
                break
            except Exception:
                pass

    cleanup_task = asyncio.create_task(_periodic_audio_cleanup())
    jd_worker_instance = None
    jd_worker_task = None
    if os.environ.get("JD_EMBED_WORKER", "true").lower() in ("true", "1", "yes"):
        from .jd_worker import create_jd_worker
        jd_worker_instance = create_jd_worker(container)
        jd_worker_task = asyncio.create_task(jd_worker_instance.run())

        def report_worker_failure(task: asyncio.Task) -> None:
            if not task.cancelled() and task.exception():
                logging.getLogger(__name__).error("JD BullMQ worker stopped", exc_info=task.exception())

        jd_worker_task.add_done_callback(report_worker_failure)
    try:
        yield
    finally:
        cleanup_task.cancel()
        jd_recovery_task.cancel()
        cv_recovery_task.cancel()
        if jd_worker_instance is not None:
            try:
                await jd_worker_instance.close()
            except Exception:
                pass
        if jd_worker_task is not None:
            jd_worker_task.cancel()
        if getattr(container, "job_worker", None):
            container.job_worker.stop()


def create_app(services: ServiceContainer | None = None) -> FastAPI:
    app = FastAPI(
        title=API_TITLE,
        version=API_VERSION,
        description=API_DESCRIPTION,
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.services = services or build_services()

    @app.middleware("http")
    async def route_logger_middleware(request: Request, call_next):
        start_time = time.perf_counter()
        client_ip = request.client.host if request.client else "127.0.0.1"
        user_agent = request.headers.get("user-agent", "-")
        user_id = None
        auth_header = request.headers.get("authorization", "")
        if auth_header.startswith("Bearer "):
            try:
                token = auth_header[7:]
                container = getattr(request.app.state, "services", None)
                if container and container.auth_service and hasattr(container.auth_service, "tokens"):
                    user_id = container.auth_service.tokens.parse(token)
            except Exception:
                pass

        response = await call_next(request)
        duration_ms = round((time.perf_counter() - start_time) * 1000, 2)

        if not request.url.path.startswith("/ws"):
            global_server_log_store.record_route_log(
                method=request.method,
                path=request.url.path,
                query=str(request.query_params) if request.query_params else "",
                status_code=response.status_code,
                duration_ms=duration_ms,
                client_ip=client_ip,
                user_agent=user_agent,
                user_id=user_id,
            )
        return response

    @app.get("/health", tags=["health"])
    async def health(request: Request) -> dict:
        container: ServiceContainer = request.app.state.services
        data: dict[str, str] = {
            "status": "ok",
            "database": check_database(container.engine),
        }
        if container.redis_client is not None:
            data["redis"] = check_redis(container.redis_client)
        return data

    app.include_router(auth_router.router)
    app.include_router(profile_router.router)
    app.include_router(catalog_router.router)
    app.include_router(admin_router.router)
    app.include_router(analytics_router.router)
    app.include_router(interview_router.router)
    app.include_router(evaluation_router.router)
    app.include_router(billing_router.router)
    app.include_router(billing_router.compat_router)
    app.include_router(report_router.router)
    app.include_router(upload_router.router)
    app.include_router(voice_router.router)
    app.include_router(onboarding_router.router)
    app.include_router(onboarding_router.admin_router)
    app.include_router(jd_interview_router.router)
    app.include_router(jobs_router.router)
    app.include_router(cv_router.router)
    app.include_router(course_router.router)
    register_error_handlers(app)

    return app


app = create_app()
