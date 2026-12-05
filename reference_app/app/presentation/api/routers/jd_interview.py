from __future__ import annotations

import asyncio
import json

import base64
import logging
from datetime import datetime, timedelta, timezone
from typing import Any
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from ....infrastructure.queue.jd_bullmq import enqueue_jd_job
from ....infrastructure.queue.groq_limiter import GroqRateLimited
from sqlalchemy.orm import Session

from ....application.container import ServiceContainer
from ....application.interview.commands import StartSessionCommand
from ....domain.errors import DomainValidationError
from ....domain.jd_interview import JDJobStatus, JDSourceType, NormalizedJD
from ....infrastructure.persistence.models.jd_interview import (
    InterviewBlueprintRecord,
    InterviewScriptRecord,
    JDGenerationJob,
    JDScriptVariantRecord,
    JDSessionSnapshotRecord,
    JobAnalysisRecord,
    NormalizedJDRecord,
)
from ..dependencies import get_container, get_current_user_id, get_optional_user_id, get_session
from ..schemas.jd_interview import (
    JDJobStatusOut,
    JDJobSummaryOut,
    JDReviewContextIn,
    JDSelectVariantIn,
    JDStartSessionIn,
    JDTextSubmissionIn,
    JDUrlSubmissionIn,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/interviews/from-jd", tags=["jd-interviews"])


def _job_created_at(job: JDGenerationJob) -> str | None:
    if job.created_at is None:
        return None
    created_at = job.created_at
    return created_at.replace(tzinfo=timezone.utc).isoformat() if created_at.tzinfo is None else created_at.isoformat()


def _get_or_create_orchestrator(container: ServiceContainer):
    if hasattr(container, "jd_orchestrator") and container.jd_orchestrator is not None:
        return container.jd_orchestrator

    from ....application.jd_interview.analyzer_service import JDAnalyzerService
    from ....application.jd_interview.orchestrator import JDWorkflowOrchestrator
    from ....application.jd_interview.question_generator import ParallelQuestionGenerator
    from ....infrastructure.queue.jd_queue import JDQueueManager

    import os
    settings = getattr(container, "settings", None)
    groq_key = (
        getattr(settings, "openai_api_key", "")
        or os.environ.get("GROQ_API_KEY", "")
        or os.environ.get("OPENAI_API_KEY", "")
    )
    groq_model = getattr(settings, "openai_model", "") or os.environ.get("GROQ_MODEL", "qwen/qwen3.8-27b")
    groq_url = getattr(settings, "openai_base_url", "") or os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1")

    deepseek_key = getattr(settings, "deepseek_api_key", "") or os.environ.get("DEEPSEEK_API_KEY", "")
    deepseek_model = getattr(settings, "deepseek_model", "") or os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
    deepseek_url = getattr(settings, "deepseek_api_url", "") or os.environ.get("DEEPSEEK_API_URL", "https://api.deepseek.com/v1")

    if deepseek_key:
        primary_key, primary_model, primary_url = deepseek_key, deepseek_model, deepseek_url
        fb_key, fb_model, fb_url = groq_key, groq_model, groq_url
    else:
        primary_key, primary_model, primary_url = groq_key, groq_model, groq_url
        fb_key, fb_model, fb_url = "", groq_model, groq_url

    analyzer = JDAnalyzerService(
        api_key=primary_key,
        model=primary_model,
        base_url=primary_url,
        fallback_api_key=fb_key,
        fallback_model=fb_model,
        fallback_base_url=fb_url,
    )
    generator = ParallelQuestionGenerator(
        api_key=primary_key,
        model=primary_model,
        base_url=primary_url,
        fallback_api_key=fb_key,
        fallback_model=fb_model,
        fallback_base_url=fb_url,
    )
    queue_mgr = JDQueueManager(redis_client=container.redis_client)

    orchestrator = JDWorkflowOrchestrator(
        session_factory=container.session_factory,
        analyzer=analyzer,
        question_generator=generator,
        queue_manager=queue_mgr,
    )
    container.jd_orchestrator = orchestrator
    container.jd_queue_manager = queue_mgr
    return orchestrator


def _init_job(session: Session, user_id: int, source_type: str, checksum: str, request_payload: dict[str, Any], is_public: bool = False) -> str:
    active_statuses = [
        JDJobStatus.PENDING.value, JDJobStatus.INGESTING.value, JDJobStatus.NORMALIZED.value,
        JDJobStatus.ANALYZING.value, JDJobStatus.PLANNING.value, JDJobStatus.GENERATING.value,
        JDJobStatus.VALIDATING.value, JDJobStatus.RETRYING.value,
        JDJobStatus.WAITING_RATE_LIMIT.value, JDJobStatus.PAUSED_QUOTA.value,
    ]
    active_jobs = (
        session.query(JDGenerationJob)
        .filter(JDGenerationJob.user_id == user_id, JDGenerationJob.status.in_(active_statuses))
        .order_by(JDGenerationJob.created_at.desc())
        .all()
    )
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=5)
    for active in active_jobs:
        updated_at = active.updated_at or active.created_at
        if updated_at and updated_at.replace(tzinfo=updated_at.tzinfo or timezone.utc) >= cutoff:
            raise HTTPException(status_code=409, detail=f"Một bộ đề đang được chuẩn bị. Theo dõi tại /practice/new?job_id={active.job_id}")

    # Auto-clean abandoned needs_review / FAILED jobs for this user older than 30 minutes to prevent orphan buildup
    stale_cutoff = datetime.now(timezone.utc) - timedelta(minutes=30)
    stale_jobs = (
        session.query(JDGenerationJob)
        .filter(
            JDGenerationJob.user_id == user_id,
            JDGenerationJob.status.in_(["needs_review", JDJobStatus.FAILED.value]),
            JDGenerationJob.updated_at < stale_cutoff,
        )
        .all()
    )
    for stale in stale_jobs:
        session.query(JDSessionSnapshotRecord).filter(
            JDSessionSnapshotRecord.job_id == stale.job_id
        ).delete(synchronize_session=False)
        session.delete(stale)
    job_id = f"jd_{uuid.uuid4().hex[:12]}"
    job = JDGenerationJob(
        job_id=job_id,
        user_id=user_id,
        source_type=source_type,
        checksum=checksum,
        status=JDJobStatus.PENDING.value,
        stage="INITIALIZED",
        progress_pct=5,
        request_payload=request_payload,
        is_public=is_public,
        schema_version=2,
    )
    session.add(job)
    session.commit()
    return job_id


async def schedule_jd_job(container: ServiceContainer, job_id: str) -> None:
    await enqueue_jd_job(job_id)


async def process_jd_job(container: ServiceContainer, job_id: str) -> None:
    orchestrator = _get_or_create_orchestrator(container)
    with container.session_factory() as session:
        job = session.get(JDGenerationJob, job_id)
        if job is None or job.status == JDJobStatus.COMPLETED.value:
            return
        payload = job.request_payload
        user_id, source_type = job.user_id, job.source_type
    if not payload:
        return
    lock_connection = None
    try:
        engine = container.session_factory.kw["bind"]
        if engine.dialect.name == "postgresql":
            lock_connection = engine.connect()
            locked = lock_connection.execute(
                text("SELECT pg_try_advisory_lock(hashtext(:job_id))"), {"job_id": job_id}
            ).scalar()
            if not locked:
                return
        with container.session_factory() as session:
            job = session.get(JDGenerationJob, job_id)
            if job is None or job.status == JDJobStatus.COMPLETED.value:
                return
        input_data = payload["input_data"]
        if source_type == JDSourceType.file.value:
            input_data = {**input_data, "content": base64.b64decode(input_data["content_base64"])}
            del input_data["content_base64"]
        await orchestrator.execute_pipeline(job_id, user_id, source_type, input_data, payload["options"])
    except GroqRateLimited:
        raise
    except Exception:
        logger.exception("JD job %s could not start; rolling back", job_id)
        orchestrator._persist_job_state(job_id, JDJobStatus.FAILED, "Tạo bộ đề thất bại; có thể thử lại.", 0)
    finally:
        if lock_connection is not None:
            lock_connection.execute(text("SELECT pg_advisory_unlock(hashtext(:job_id))"), {"job_id": job_id})
            lock_connection.close()



@router.post("/text", response_model=JDJobStatusOut, status_code=status.HTTP_202_ACCEPTED)
async def submit_jd_text(
    payload: JDTextSubmissionIn,
    user_id: int = Depends(get_current_user_id),
    session: Session = Depends(get_session),
    container: ServiceContainer = Depends(get_container),
) -> JDJobStatusOut:
    request_payload = {"input_data": {"text": payload.text}, "options": {"duration_minutes": payload.duration_minutes, "difficulty": payload.difficulty, "language": payload.language}}
    job_id = _init_job(session, user_id, JDSourceType.text.value,
                       NormalizedJD.calculate_checksum(payload.text), request_payload, is_public=payload.is_public)
    await schedule_jd_job(container, job_id)

    return JDJobStatusOut(
        job_id=job_id,
        status="PENDING",
        stage="Đã tiếp nhận yêu cầu phân tích JD...",
        progress_pct=5,
    )


@router.post("/url", response_model=JDJobStatusOut, status_code=status.HTTP_202_ACCEPTED)
async def submit_jd_url(
    payload: JDUrlSubmissionIn,
    user_id: int = Depends(get_current_user_id),
    session: Session = Depends(get_session),
    container: ServiceContainer = Depends(get_container),
) -> JDJobStatusOut:
    request_payload = {"input_data": {"url": payload.url}, "options": {"duration_minutes": payload.duration_minutes, "difficulty": payload.difficulty, "language": payload.language}}
    job_id = _init_job(session, user_id, JDSourceType.url.value,
                       NormalizedJD.calculate_checksum(payload.url), request_payload, is_public=payload.is_public)
    await schedule_jd_job(container, job_id)

    return JDJobStatusOut(
        job_id=job_id,
        status="PENDING",
        stage="Đã tiếp nhận đường dẫn JD, chuẩn bị tải nội dung...",
        progress_pct=5,
    )


@router.post("/file", response_model=JDJobStatusOut, status_code=status.HTTP_202_ACCEPTED)
async def submit_jd_file(
    file: UploadFile = File(...),
    duration_minutes: int = Form(45),
    difficulty: int | None = Form(None),
    language: str = Form("vi"),
    is_public: bool = Form(False),
    user_id: int = Depends(get_current_user_id),
    session: Session = Depends(get_session),
    container: ServiceContainer = Depends(get_container),
) -> JDJobStatusOut:
    content = await file.read(5 * 1024 * 1024 + 1)
    if not content:
        raise HTTPException(status_code=400, detail="Tệp tải lên không có dữ liệu")
    if len(content) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Tệp JD vượt quá 5 MB")
    request_payload = {
        "input_data": {"filename": file.filename, "content_base64": base64.b64encode(content).decode("ascii")},
        "options": {"duration_minutes": duration_minutes, "difficulty": difficulty, "language": language},
    }
    job_id = _init_job(session, user_id, JDSourceType.file.value,
                       NormalizedJD.calculate_checksum(content.hex()), request_payload, is_public=is_public)
    await schedule_jd_job(container, job_id)

    return JDJobStatusOut(
        job_id=job_id,
        status="PENDING",
        stage="Đã nhận tệp tài liệu JD, chuẩn bị giải mã văn bản...",
        progress_pct=5,
    )


def _resolve_linked_job(session: Session, job: JDGenerationJob) -> tuple[Any | None, bool]:
    """Tìm JobPostingRecord liên kết từ JDGenerationJob."""
    from ....infrastructure.persistence.models.job_aggregator import JobPostingRecord, JobCompanyRecord

    if job.normalized_jd and job.normalized_jd.original_url:
        url = job.normalized_jd.original_url.strip()
        if url.startswith("job:"):
            job_post_id = url[4:].strip()
            posting = session.get(JobPostingRecord, job_post_id)
            if posting:
                return posting, False

    if job.checksum:
        posting = (
            session.query(JobPostingRecord)
            .filter(JobPostingRecord.content_fingerprint == job.checksum)
            .first()
        )
        if posting:
            return posting, False

    if job.analysis and job.analysis.job_title and job.analysis.company_name:
        clean_comp = job.analysis.company_name.strip()
        if clean_comp:
            posting = (
                session.query(JobPostingRecord)
                .join(JobCompanyRecord, JobCompanyRecord.company_id == JobPostingRecord.company_id)
                .filter(
                    JobPostingRecord.title == job.analysis.job_title,
                    JobCompanyRecord.company_name.ilike(f"%{clean_comp}%"),
                )
                .first()
            )
            if posting:
                return posting, False

    return None, True


def _format_job_summary(job: JDGenerationJob, session: Session | None = None) -> JDJobSummaryOut:
    role = "Software Engineer"
    seniority = "junior"
    company = ""
    focus_areas: list[str] = []
    total_questions = 0
    estimated_minutes = 45

    if job.analysis:
        role = job.analysis.job_title or role
        seniority = job.analysis.seniority or seniority
        company = job.analysis.company_name or ""
        focus_areas = job.analysis.required_skills or []

    if job.blueprint:
        role = job.blueprint.target_role or role
        seniority = job.blueprint.seniority or seniority
        if job.blueprint.competencies:
            focus_areas = job.blueprint.competencies
        if job.blueprint.total_duration_minutes:
            estimated_minutes = job.blueprint.total_duration_minutes

    if job.script:
        total_questions = job.script.total_questions
        estimated_minutes = job.script.estimated_minutes

    origin_job_id = None
    company_logo_url = None
    company_banner_url = None
    skills: list[str] = []
    is_custom_jd = True

    if session:
        posting, is_custom = _resolve_linked_job(session, job)
        is_custom_jd = is_custom
        if posting:
            origin_job_id = posting.job_id
            if posting.company:
                company_logo_url = posting.company.logo_url
                company_banner_url = posting.company.banner_url
                if not company and posting.company.company_name:
                    company = posting.company.company_name
            skills = posting.skills_required or posting.technologies or []

    if not skills:
        skills = focus_areas

    return JDJobSummaryOut(
        job_id=job.job_id,
        status=job.status,
        stage=job.stage,
        progress_pct=job.progress_pct,
        source_type=job.source_type,
        role=role,
        seniority=seniority,
        company_name=company,
        focus_areas=focus_areas,
        total_questions=total_questions,
        estimated_minutes=estimated_minutes,
        session_id=job.session_id,
        created_at=job.created_at.isoformat() if job.created_at else None,
        is_public=bool(getattr(job, "is_public", False)),
        error=job.error_message,
        origin_job_id=origin_job_id,
        company_logo_url=company_logo_url,
        company_banner_url=company_banner_url,
        skills=skills,
        is_custom_jd=is_custom_jd,
        schema_version=getattr(job, "schema_version", 1),
    )


@router.get("/community-jobs", response_model=list[JDJobSummaryOut])
def get_community_jd_jobs(
    limit: int = 30,
    offset: int = 0,
    session: Session = Depends(get_session),
) -> list[JDJobSummaryOut]:
    query = (
        session.query(JDGenerationJob)
        .filter(
            JDGenerationJob.is_public.is_(True),
            JDGenerationJob.status == JDJobStatus.COMPLETED.value,
        )
        .order_by(JDGenerationJob.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    jobs = query.all()
    return [_format_job_summary(job, session=session) for job in jobs]


@router.get("/notifications")
def unread_jd_notifications(
    user_id: int = Depends(get_current_user_id),
    session: Session = Depends(get_session),
) -> list[dict[str, str]]:
    jobs = session.query(JDGenerationJob).filter(
        JDGenerationJob.user_id == user_id,
        JDGenerationJob.status == JDJobStatus.COMPLETED.value,
        JDGenerationJob.notification_pending.is_(True),
    ).order_by(JDGenerationJob.created_at.desc()).limit(20).all()
    return [{"job_id": job.job_id, "message": "Buổi phỏng vấn từ JD đã sẵn sàng"} for job in jobs]


@router.post("/jobs/{job_id}/notification-read", status_code=204)
def acknowledge_jd_notification(
    job_id: str,
    user_id: int = Depends(get_current_user_id),
    session: Session = Depends(get_session),
) -> None:
    job = session.get(JDGenerationJob, job_id)
    if job is None or job.user_id != user_id:
        raise HTTPException(status_code=404, detail="Không tìm thấy thông báo")
    if job.status != JDJobStatus.COMPLETED.value:
        raise HTTPException(status_code=409, detail="Buổi phỏng vấn chưa sẵn sàng")
    job.notification_pending = False
    session.commit()


@router.get("/my-jobs", response_model=list[JDJobSummaryOut])
def get_my_jd_jobs(
    limit: int = 30,
    offset: int = 0,
    user_id: int = Depends(get_current_user_id),
    session: Session = Depends(get_session),
) -> list[JDJobSummaryOut]:
    query = (
        session.query(JDGenerationJob)
        .filter(JDGenerationJob.user_id == user_id)
        .order_by(JDGenerationJob.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    jobs = query.all()
    if not jobs:
        return []

    return [_format_job_summary(job, session=session) for job in jobs]


@router.get("/jobs/{job_id}/status", response_model=JDJobStatusOut)
def get_job_status(
    job_id: str,
    user_id: int | None = Depends(get_optional_user_id),
    session: Session = Depends(get_session),
    container: ServiceContainer = Depends(get_container),
) -> JDJobStatusOut:
    job_record = session.get(JDGenerationJob, job_id)
    if not job_record:
        raise HTTPException(status_code=404, detail="Không tìm thấy thông tin tiến trình JD này")

    # Private job privacy protection: enforce owner or admin access
    if not bool(getattr(job_record, "is_public", False)):
        if not user_id:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để xem tiến trình JD này")
        if job_record.user_id != user_id:
            try:
                user = container.auth_service.get_user(session, user_id)
                if getattr(user, "role", None) != "admin":
                    raise HTTPException(status_code=403, detail="Forbidden: You do not own this JD interview job")
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(status_code=403, detail="Forbidden: You do not own this JD interview job")

    orchestrator = _get_or_create_orchestrator(container)
    draft = session.query(JDScriptVariantRecord).filter_by(variant_id=f"draft_{job_id}").first()
    if draft is None and job_record.status not in (JDJobStatus.COMPLETED.value, "needs_review"):
        draft = session.query(JDScriptVariantRecord).filter_by(variant_id=f"var_{job_id}_1").first()
    partial_questions = [question for stage in ("warmup", "technical", "closing")
                         for question in (draft.stage_pools or {}).get(stage, [])] if draft else []
    if job_record.status not in (JDJobStatus.COMPLETED.value, "needs_review", JDJobStatus.FAILED.value):
        return JDJobStatusOut(job_id=job_id, status=job_record.status, stage=job_record.stage,
            progress_pct=job_record.progress_pct, created_at=_job_created_at(job_record), completed_questions=len(partial_questions),
            partial_questions=partial_questions, can_edit=job_record.user_id == user_id)
    queue_state = orchestrator.queue_manager.get_job_state(job_id)
    if queue_state and not job_record.variants and job_record.status not in (JDJobStatus.COMPLETED.value, "needs_review", "FAILED"):
        res = queue_state.get("result")
        return JDJobStatusOut(
            job_id=job_id,
            status=queue_state.get("status", "PENDING"),
            stage=queue_state.get("stage", "Đang xử lý..."),
            progress_pct=queue_state.get("progress_pct", 0),
            created_at=_job_created_at(job_record),
            result=res,
            error=queue_state.get("error"),
            warnings=[],
        )

    result = None
    all_warnings: list[str] = []

    if job_record.status in (JDJobStatus.COMPLETED.value, "needs_review") or job_record.variants:
        script_rec = session.query(InterviewScriptRecord).filter_by(job_id=job_id).first()
        bp_rec = session.query(InterviewBlueprintRecord).filter_by(job_id=job_id).first()
        variant_recs = session.query(JDScriptVariantRecord).filter_by(job_id=job_id).all()

        if job_record.analysis and job_record.analysis.warnings:
            all_warnings.extend(job_record.analysis.warnings)

        selected_variant = next(
            (v for v in variant_recs if v.variant_id == job_record.selected_variant_id),
            variant_recs[0] if variant_recs else None,
        )
        if selected_variant and selected_variant.warnings:
            all_warnings.extend(selected_variant.warnings)

        all_warnings = list(dict.fromkeys(all_warnings))

        if script_rec or variant_recs or job_record.analysis:
            company_name = job_record.analysis.company_name if job_record.analysis else ""
            posting, is_custom_jd = _resolve_linked_job(session, job_record)
            origin_job_id = posting.job_id if posting else None
            company_logo_url = posting.company.logo_url if (posting and posting.company) else None
            company_banner_url = posting.company.banner_url if (posting and posting.company) else None
            if posting and posting.company and not company_name:
                company_name = posting.company.company_name
            skills = (posting.skills_required or posting.technologies) if posting else ((bp_rec.competencies if bp_rec else []) or [])

            result = {
                "script_id": script_rec.script_id if script_rec else None,
                "job_id": job_id,
                "role": job_record.analysis.job_title if (job_record.analysis and job_record.analysis.job_title) else (bp_rec.target_role if bp_rec else ""),
                "seniority": job_record.analysis.seniority if (job_record.analysis and job_record.analysis.seniority) else (bp_rec.seniority if bp_rec else ""),
                "industry": job_record.analysis.industry if job_record.analysis else "",
                "professional_domain": job_record.analysis.professional_domain if job_record.analysis else "",
                "company_name": company_name or "",
                "company_logo_url": company_logo_url,
                "company_banner_url": company_banner_url,
                "origin_job_id": origin_job_id,
                "skills": skills,
                "is_custom_jd": is_custom_jd,
                "focus_areas": bp_rec.competencies if bp_rec else [],
                "total_questions": script_rec.total_questions if script_rec else sum(len(items) for items in (selected_variant.stage_pools or {}).values()) if selected_variant else 0,
                "estimated_minutes": script_rec.estimated_minutes if script_rec else 45,
                "questions": script_rec.items if script_rec else [question for stage in ("warmup", "technical", "closing") for question in (selected_variant.stage_pools or {}).get(stage, [])] if selected_variant else [],
                "warnings": all_warnings,
                "selected_variant_id": job_record.selected_variant_id,
                "schema_version": getattr(job_record, "schema_version", 1),
                "variants": [
                    {
                        "variant_id": v.variant_id,
                        "status": v.status,
                        "quality_score": v.quality_score,
                        "warnings": v.warnings or [],
                        "stage_pools": v.stage_pools,
                    }
                    for v in variant_recs
                ],
                "context": {
                    "role_title": job_record.analysis.job_title,
                    "seniority": job_record.analysis.seniority,
                    "industry": job_record.analysis.industry,
                    "professional_domain": job_record.analysis.professional_domain,
                    "domain_confidence": job_record.analysis.domain_confidence,
                    "responsibilities": job_record.analysis.responsibilities,
                    "required_skills": job_record.analysis.required_skills,
                    "evidence": job_record.analysis.evidence or [],
                    "analysis_status": job_record.analysis.analysis_status,
                    "warnings": job_record.analysis.warnings or [],
                } if job_record.analysis else None,
            }

    return JDJobStatusOut(
        job_id=job_id,
        status=job_record.status,
        stage=job_record.stage,
        progress_pct=job_record.progress_pct,
        created_at=_job_created_at(job_record),
        completed_questions=len(result["questions"]) if result else len(partial_questions),
        partial_questions=partial_questions if job_record.status == JDJobStatus.FAILED.value else [],
        result=result,
        error=job_record.error_message,
        warnings=all_warnings,
        can_edit=job_record.user_id == user_id,
    )


@router.get("/jobs/{job_id}/status/stream")
async def stream_job_progress(
    job_id: str,
    user_id: int = Depends(get_current_user_id),
    session: Session = Depends(get_session),
    container: ServiceContainer = Depends(get_container),
) -> StreamingResponse:
    job = session.get(JDGenerationJob, job_id)
    if job is None or job.user_id != user_id:
        raise HTTPException(status_code=404, detail="Không tìm thấy tiến trình JD")

    async def events():
        last_state = None
        while True:
            with container.session_factory() as event_session:
                current = event_session.get(JDGenerationJob, job_id)
                if current is None:
                    break
                draft = event_session.query(JDScriptVariantRecord).filter_by(variant_id=f"draft_{job_id}").first()
                if draft is None and current.status not in (JDJobStatus.COMPLETED.value, "needs_review"):
                    draft = event_session.query(JDScriptVariantRecord).filter_by(variant_id=f"var_{job_id}_1").first()
                questions = [item for stage in ("warmup", "technical", "closing")
                             for item in (draft.stage_pools or {}).get(stage, [])] if draft else []
                state = {"status": current.status, "stage": current.stage, "progress_pct": current.progress_pct,
                         "created_at": _job_created_at(current),
                         "completed_questions": len(questions), "total_questions": 25, "partial_questions": questions,
                         "error": current.error_message}
            encoded = json.dumps(state, ensure_ascii=False)
            if encoded != last_state:
                yield f"data: {encoded}\n\n"
                last_state = encoded
            if state["status"] in (JDJobStatus.COMPLETED.value, "needs_review", JDJobStatus.FAILED.value):
                break
            await asyncio.sleep(0.25)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/jobs/{job_id}/review-context", response_model=JDJobStatusOut)
async def review_and_update_jd_context(
    job_id: str,
    payload: JDReviewContextIn,
    user_id: int = Depends(get_current_user_id),
    session: Session = Depends(get_session),
    container: ServiceContainer = Depends(get_container),
) -> JDJobStatusOut:
    job = session.query(JDGenerationJob).filter_by(job_id=job_id).with_for_update().first()
    if job is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy tiến trình JD")
    if job.user_id != user_id:
        raise HTTPException(status_code=403, detail="Bạn không sở hữu bộ đề này")
    if job.analysis is None:
        raise HTTPException(status_code=400, detail="Chưa có dữ liệu phân tích JD để chỉnh sửa")
    if job.status not in (JDJobStatus.COMPLETED.value, "needs_review", JDJobStatus.FAILED.value):
        raise HTTPException(status_code=409, detail="Bộ đề đang được tạo, vui lòng chờ hoàn tất")

    analysis = job.analysis
    for field, value in (
        ("job_title", payload.role_title), ("industry", payload.industry),
        ("professional_domain", payload.professional_domain), ("company_name", payload.company),
    ):
        if value is not None:
            setattr(analysis, field, value.strip())
    if payload.seniority and payload.seniority != "unknown":
        analysis.seniority = payload.seniority.strip().lower()
    if payload.responsibilities is not None:
        analysis.responsibilities = payload.responsibilities
    if payload.required_skills is not None:
        analysis.required_skills = payload.required_skills
    analysis.analysis_status = "ready"
    analysis.warnings = []
    payload_dict = dict(job.request_payload or {})
    payload_dict["context_confirmed"] = True
    job.request_payload = payload_dict

    if job.blueprint:
        job.blueprint.target_role = analysis.job_title
        job.blueprint.seniority = analysis.seniority

    validated = session.query(JDScriptVariantRecord).filter_by(job_id=job_id, status="validated").first()
    if validated:
        job.status = JDJobStatus.COMPLETED.value
        job.stage = "Vai trò đã xác nhận; bộ đề sẵn sàng"
        job.progress_pct = 100
        job.error_message = None
        session.commit()
    else:
        job.status = JDJobStatus.PENDING.value
        job.stage = "Đã xác nhận vai trò; đang tạo bộ câu hỏi..."
        job.progress_pct = max(job.progress_pct or 0, 18) if (job.progress_pct or 0) < 95 else 18
        job.error_message = None
        session.commit()

        orchestrator = _get_or_create_orchestrator(container)
        orchestrator.queue_manager.update_job_progress(
            job_id=job_id,
            status=JDJobStatus.PENDING.value,
            stage=job.stage,
            progress_pct=job.progress_pct,
        )
        from ....infrastructure.queue.jd_bullmq import enqueue_jd_job
        await enqueue_jd_job(job_id)

    return get_job_status(job_id, user_id=user_id, session=session, container=container)


@router.post("/jobs/{job_id}/select-variant")
def select_jd_variant(
    job_id: str,
    payload: JDSelectVariantIn,
    user_id: int = Depends(get_current_user_id),
    session: Session = Depends(get_session),
    container: ServiceContainer = Depends(get_container),
) -> dict[str, Any]:
    job_record = session.get(JDGenerationJob, job_id)
    if not job_record:
        raise HTTPException(status_code=404, detail="Không tìm thấy tiến trình JD")

    if job_record.user_id != user_id:
        try:
            user = container.auth_service.get_user(session, user_id)
            if getattr(user, "role", None) != "admin":
                raise HTTPException(status_code=403, detail="Forbidden: You do not own this JD interview job")
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=403, detail="Forbidden: You do not own this JD interview job")

    variant = session.query(JDScriptVariantRecord).filter_by(job_id=job_id, variant_id=payload.variant_id).first()
    if not variant:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy biến thể {payload.variant_id}")
    if variant.status != "validated":
        raise HTTPException(status_code=400, detail=f"Biến thể '{payload.variant_id}' chưa đạt kiểm định chất lượng (trạng thái: {variant.status}). Không thể lựa chọn.")

    job_record.selected_variant_id = variant.variant_id

    # Update legacy flat script
    flat_items: list[dict[str, Any]] = []
    order_idx = 1
    for stage_key in ["warmup", "technical", "closing"]:
        stage_q_list = variant.stage_pools.get(stage_key, [])
        for q in stage_q_list:
            item_copy = dict(q)
            item_copy["order_index"] = order_idx
            flat_items.append(item_copy)
            order_idx += 1

    old_script = session.query(InterviewScriptRecord).filter_by(job_id=job_id).first()
    if old_script:
        old_script.items = flat_items
        old_script.total_questions = len(flat_items)
    else:
        new_script = InterviewScriptRecord(
            job_id=job_id,
            script_id=f"script_{uuid.uuid4().hex[:12]}",
            total_questions=len(flat_items),
            estimated_minutes=45,
            items=flat_items,
        )
        session.add(new_script)

    session.commit()
    return {"status": "ok", "selected_variant_id": variant.variant_id}


@router.post("/jobs/{job_id}/start-session")
def start_interview_from_jd_job(
    job_id: str,
    payload: JDStartSessionIn,
    user_id: int = Depends(get_current_user_id),
    session: Session = Depends(get_session),
    container: ServiceContainer = Depends(get_container),
) -> dict[str, Any]:
    job_record = session.get(JDGenerationJob, job_id)
    if not job_record:
        raise HTTPException(status_code=404, detail="Không tìm thấy tiến trình tạo phỏng vấn")

    if not bool(getattr(job_record, "is_public", False)) and job_record.user_id != user_id:
        try:
            user = container.auth_service.get_user(session, user_id)
            if getattr(user, "role", None) != "admin":
                raise HTTPException(status_code=403, detail="Forbidden: You do not own this JD interview job")
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=403, detail="Forbidden: You do not own this JD interview job")

    # 1. Job lifecycle status check
    if job_record.status in (JDJobStatus.FAILED.value, JDJobStatus.CANCELLED.value):
        raise HTTPException(
            status_code=400,
            detail="Tiến trình phân tích JD không hợp lệ hoặc đã kết thúc thất bại."
        )
    if job_record.status != JDJobStatus.COMPLETED.value:
        raise HTTPException(
            status_code=400,
            detail="Kịch bản phỏng vấn chưa hoàn tất xử lý. Vui lòng đợi tiến trình hoàn thành."
        )

    # 2. Strict variant resolution & Quality Gate (Fail-closed)
    chosen_variant: JDScriptVariantRecord | None = None
    if payload.variant_id:
        chosen_variant = session.query(JDScriptVariantRecord).filter_by(
            job_id=job_id, variant_id=payload.variant_id
        ).first()
        if not chosen_variant:
            raise HTTPException(
                status_code=400,
                detail=f"Biến thể bộ đề '{payload.variant_id}' không tồn tại trong phiên này."
            )
        if chosen_variant.status != "validated":
            raise HTTPException(
                status_code=400,
                detail=f"Biến thể bộ đề '{payload.variant_id}' chưa đạt kiểm định chất lượng (trạng thái: {chosen_variant.status}). Không thể bắt đầu phỏng vấn."
            )
    else:
        # Check job_record.selected_variant_id if valid
        if job_record.selected_variant_id:
            cand = session.query(JDScriptVariantRecord).filter_by(
                job_id=job_id, variant_id=job_record.selected_variant_id
            ).first()
            if cand and cand.status == "validated":
                chosen_variant = cand

        # Otherwise pick the latest validated variant
        if not chosen_variant:
            chosen_variant = (
                session.query(JDScriptVariantRecord)
                .filter_by(job_id=job_id, status="validated")
                .order_by(JDScriptVariantRecord.context_version.desc(), JDScriptVariantRecord.id.desc())
                .first()
            )

    if not chosen_variant or chosen_variant.status != "validated":
        raise HTTPException(
            status_code=400,
            detail="Không có biến thể bộ đề nào đạt tiêu chuẩn kiểm định chất lượng để bắt đầu phỏng vấn."
        )

    if not chosen_variant.stage_pools or not isinstance(chosen_variant.stage_pools, dict):
        raise HTTPException(
            status_code=400,
            detail="Biến thể bộ đề không có danh mục câu hỏi hợp lệ."
        )

    bp_rec = session.query(InterviewBlueprintRecord).filter_by(job_id=job_id).first()
    script_rec = session.query(InterviewScriptRecord).filter_by(job_id=job_id).first()

    effective_user_id = user_id
    from ....infrastructure.persistence.models.session import InterviewSession as OrmInterviewSession
    from ....infrastructure.persistence.models.enums import ExperienceLevel, Language, SessionMode, SessionStatus
    from ....infrastructure.persistence.models.session_plan import InterviewSessionConfig

    seniority_raw = (
        job_record.analysis.seniority if (job_record.analysis and job_record.analysis.seniority != "unknown")
        else (bp_rec.seniority if bp_rec and bp_rec.seniority != "unknown" else "junior")
    )
    seniority_val = "senior" if seniority_raw == "lead" else (seniority_raw if seniority_raw in ("intern", "fresher", "junior", "mid", "senior") else "junior")

    orm_session = OrmInterviewSession(
        candidate_id=effective_user_id,
        domain_id=None,
        role_id=None,
        experience_level=ExperienceLevel(seniority_val),
        language=Language.vi,
        mode=SessionMode(payload.mode) if payload.mode in ("text", "voice") else SessionMode.text,
        barge_in_enabled=payload.barge_in_enabled,
        status=SessionStatus.in_progress,
    )
    session.add(orm_session)
    session.flush()

    job_record.session_id = orm_session.session_id

    # 3. Apply stage_configs, question filtering, and turn budgets into snapshot
    stage_cfg_map: dict[str, dict[str, Any]] = {}
    if payload.stage_configs:
        for cfg in payload.stage_configs:
            if isinstance(cfg, dict) and cfg.get("stage_key"):
                stage_cfg_map[str(cfg["stage_key"])] = cfg

    # Determine ordered selected stages
    if payload.selected_stages:
        selected_stages = [s for s in payload.selected_stages if s in ("warmup", "technical", "closing")]
    elif payload.stage_configs:
        selected_stages = [str(cfg["stage_key"]) for cfg in payload.stage_configs if cfg.get("stage_key") in ("warmup", "technical", "closing")]
    else:
        selected_stages = ["warmup", "technical", "closing"]

    if not selected_stages:
        selected_stages = ["technical"]

    import random
    import secrets

    duration_minutes = payload.duration_minutes or (bp_rec.total_duration_minutes if bp_rec else 45)
    stage_weight = {"warmup": 1, "technical": 4, "closing": 1}
    selected_weight = sum(stage_weight[stage] for stage in selected_stages)

    selection_seed = secrets.randbits(63)
    rng = random.Random(selection_seed)
    planned_q_ids_by_stage: dict[str, list[str]] = {}
    chosen_stage_items: list[dict[str, Any]] = []

    for stage_key in selected_stages:
        pool_for_stage: list[dict[str, Any]] = list(chosen_variant.stage_pools.get(stage_key, []))
        cfg = stage_cfg_map.get(stage_key, {})

        stage_minutes = duration_minutes * stage_weight[stage_key] / selected_weight
        default_max = max(1, int(stage_minutes * 0.3 + 0.5))
        max_turns = int(cfg.get("max_turns") or min(default_max, len(pool_for_stage)))
        if max_turns < 1 or max_turns > default_max or max_turns > len(pool_for_stage):
            raise HTTPException(status_code=400, detail=f"Chặng {stage_key} cần từ 1 đến {min(default_max, len(pool_for_stage))} câu cho thời lượng này.")
        source_mode = cfg.get("source_mode", "auto_random")
        if source_mode not in ("auto_random", "manual", "mixed"):
            raise HTTPException(status_code=400, detail=f"Nguồn câu hỏi không hợp lệ: {source_mode}")
        selected_q_ids = [x for x in (cfg.get("selected_question_ids") or []) if x is not None]
        if len({str(value).strip() for value in selected_q_ids}) != len(selected_q_ids):
            raise HTTPException(status_code=400, detail=f"Chặng {stage_key} có câu hỏi tự chọn bị trùng.")

        if source_mode == "mixed" and len(selected_q_ids) >= max_turns:
            raise HTTPException(status_code=400, detail=f"Chặng {stage_key} cần chừa ít nhất một câu bốc ngẫu nhiên.")
        if source_mode == "mixed" and not selected_q_ids:
            raise HTTPException(status_code=400, detail=f"Chặng {stage_key} cần ít nhất một câu tự chọn.")
        if source_mode == "auto_random":
            selected_q_ids = []

        planned_questions: list[dict[str, Any]] = []
        if selected_q_ids:
            # Reject if manual question count exceeds max_turns budget
            if len(selected_q_ids) > max_turns:
                raise HTTPException(
                    status_code=400,
                    detail=f"Số lượng câu hỏi đã chọn cho chặng '{stage_key}' ({len(selected_q_ids)} câu) vượt quá ngân sách số lượt tối đa ({max_turns} lượt). Vui lòng điều chỉnh lại cấu hình.",
                )

            # Strict question ID matching - NO silent fallback!
            matched_questions: list[dict[str, Any]] = []
            for sel_id in selected_q_ids:
                sel_str = str(sel_id).strip()
                matched_item = None
                for idx, q in enumerate(pool_for_stage):
                    q_id = str(q.get("id", "")).strip()
                    q_order = str(q.get("order_index", "")).strip()
                    stage_idx_str = f"{stage_key}_{idx+1}"
                    jd_stage_idx_str = f"jd-{stage_key}-{idx+1}"
                    one_based_idx_str = str(idx + 1)

                    if sel_str in (q_id, q_order, stage_idx_str, jd_stage_idx_str, one_based_idx_str):
                        matched_item = q
                        break

                if not matched_item:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Câu hỏi mã '{sel_id}' đã chọn không tồn tại trong danh mục chặng '{stage_key}'. Vui lòng kiểm tra lại danh sách câu hỏi.",
                    )
                matched_questions.append(matched_item)

            if source_mode == "manual" and len(matched_questions) != max_turns:
                raise HTTPException(status_code=400, detail=f"Chặng {stage_key} cần chọn đúng {max_turns} câu từ kho JD.")
            planned_questions = matched_questions
            if source_mode == "mixed":
                selected_positions = {id(question) for question in matched_questions}
                remaining = [question for question in pool_for_stage if id(question) not in selected_positions]
                planned_questions.extend(rng.sample(remaining, min(max_turns - len(matched_questions), len(remaining))))
        else:
            if source_mode == "manual":
                raise HTTPException(status_code=400, detail=f"Chặng {stage_key} cần chọn đúng {max_turns} câu từ kho JD.")
            planned_questions = rng.sample(pool_for_stage, min(max_turns, len(pool_for_stage)))

        stage_planned_ids = []
        for idx, q in enumerate(planned_questions):
            q_id = str(q.get("id") or f"jd-{stage_key}-{q.get('order_index') or idx+1}")
            stage_planned_ids.append(q_id)
            chosen_stage_items.append({
                "id": q_id,
                "stage": stage_key,
                "type": q.get("subtype", "domain_knowledge"),
                "question": q.get("question_text", ""),
                "signals": q.get("expected_signals", ["Trả lời có cấu trúc và ví dụ cụ thể"]),
                "rationale": q.get("rationale", ""),
                "sample_good_answer": q.get("sample_good_answer", ""),
                "follow_up_probes": q.get("follow_up_probes", []),
                "evidence_ids": q.get("jd_evidence_ids", []),
                "required": True,
                "status": "not_asked",
                "evidence": {},
                "answers": [],
                "probes": 0,
            })
        planned_q_ids_by_stage[stage_key] = stage_planned_ids

        # Persist session stage configuration
        session.add(InterviewSessionConfig(
            session_id=orm_session.session_id,
            stage_key=stage_key,
            stage_order=selected_stages.index(stage_key) + 1,
            source_mode=source_mode,
            min_turns=int(cfg.get("min_turns") or 1),
            max_turns=max_turns,
            selected_question_ids=stage_planned_ids,
            difficulty_filter=cfg.get("difficulty_filter"),
        ))

    first_q_text = chosen_stage_items[0]["question"] if chosen_stage_items else "Xin chào, bạn đã sẵn sàng bắt đầu chưa?"

    role_title = (
        job_record.analysis.job_title if job_record.analysis
        else (bp_rec.target_role if bp_rec else "Software Engineer")
    )
    industry_domain = (
        (job_record.analysis.professional_domain or job_record.analysis.industry) if job_record.analysis
        else (bp_rec.industry if bp_rec and getattr(bp_rec, "industry", None) else "Chuyên môn")
    )
    company_name = job_record.analysis.company_name if job_record.analysis else ""

    # Create immutable JDSessionSnapshotRecord
    snapshot_rec = JDSessionSnapshotRecord(
        session_id=orm_session.session_id,
        job_id=job_id,
        variant_id=chosen_variant.variant_id if chosen_variant else "legacy",
        context_version=getattr(chosen_variant, "context_version", 1) if chosen_variant else 1,
        role_title=role_title,
        domain=industry_domain,
        selection_seed=selection_seed,
        seniority=seniority_val,
        language="vi",
        company=company_name or None,
        selected_stages=selected_stages,
        planned_question_ids_by_stage=planned_q_ids_by_stage,
        stage_items=chosen_stage_items,
    )
    session.add(snapshot_rec)
    session.commit()

    posting, is_custom_jd = _resolve_linked_job(session, job_record)
    origin_job_id = posting.job_id if posting else None
    company_logo_url = posting.company.logo_url if (posting and posting.company) else None
    if posting and posting.company and not company_name:
        company_name = posting.company.company_name

    return {
        "session_id": orm_session.session_id,
        "first_question": first_q_text,
        "script_id": script_rec.script_id if script_rec else None,
        "variant_id": chosen_variant.variant_id if chosen_variant else None,
        "role": role_title,
        "seniority": seniority_val,
        "industry": job_record.analysis.industry if job_record.analysis else industry_domain,
        "professional_domain": industry_domain,
        "company_name": company_name or "",
        "company_logo_url": company_logo_url,
        "origin_job_id": origin_job_id,
        "is_custom_jd": is_custom_jd,
        "focus_areas": bp_rec.competencies if bp_rec else [],
        "total_questions": len(chosen_stage_items),
        "estimated_minutes": duration_minutes,
        "all_questions": [item["question"] for item in chosen_stage_items],
    }


@router.delete("/jobs/{job_id}", status_code=status.HTTP_200_OK)
@router.post("/jobs/{job_id}/cancel", status_code=status.HTTP_200_OK)
async def cancel_jd_job(
    job_id: str,
    user_id: int = Depends(get_current_user_id),
    session: Session = Depends(get_session),
    container: ServiceContainer = Depends(get_container),
) -> dict[str, Any]:
    job_record = session.get(JDGenerationJob, job_id)
    if not job_record:
        raise HTTPException(status_code=404, detail="Không tìm thấy tiến trình tạo phỏng vấn")

    if job_record.user_id != user_id:
        try:
            user = container.auth_service.get_user(session, user_id)
            if getattr(user, "role", None) != "admin":
                raise HTTPException(status_code=403, detail="Forbidden: You do not own this JD interview job")
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=403, detail="Forbidden: You do not own this JD interview job")

    if job_record.status == JDJobStatus.COMPLETED.value:
        raise HTTPException(
            status_code=400,
            detail="Bộ đề đã hoàn tất, không thể hủy tiến trình chuẩn bị.",
        )

    orchestrator = _get_or_create_orchestrator(container)
    orchestrator.queue_manager.mark_cancelled(job_id)

    try:
        from ....infrastructure.queue.jd_bullmq import remove_jd_job
        await remove_jd_job(job_id)
    except Exception:
        pass

    session.query(JDSessionSnapshotRecord).filter(
        JDSessionSnapshotRecord.job_id == job_id
    ).delete(synchronize_session=False)
    session.delete(job_record)
    session.commit()

    return {
        "status": "cancelled",
        "job_id": job_id,
        "message": "Đã hủy và dọn sạch toàn bộ dữ liệu bộ đề đang chuẩn bị.",
    }
