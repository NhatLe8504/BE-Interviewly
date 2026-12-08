from __future__ import annotations

import logging
import time
from dataclasses import fields
from typing import Any
import uuid

from sqlalchemy.orm import sessionmaker

from ...domain.errors import DomainValidationError
from ...domain.jd_interview import (
    InterviewBlueprint,
    BlueprintSection,
    JDEvidence,
    InterviewScript,
    JDJobStatus,
    JDScriptVariantV2,
    JDSourceType,
    JobAnalysis,
    NormalizedJD,
    ScriptItem,
)
from ...infrastructure.persistence.models.jd_interview import (
    InterviewBlueprintRecord,
    InterviewScriptRecord,
    JDGenerationJob,
    JDScriptVariantRecord,
    JDSessionSnapshotRecord,
    JobAnalysisRecord,
    NormalizedJDRecord,
)
from ...infrastructure.queue.jd_queue import JDQueueManager
from ...infrastructure.queue.groq_limiter import GroqRateLimited
from .analyzer_service import InterviewPlannerService, JDAnalyzerService
from .ingestion_service import FileIngestionService, TextNormalizer, UrlIngestionService
from .question_generator import ParallelQuestionGenerator, QuestionAggregator, QualityGateValidator

logger = logging.getLogger(__name__)


class JobCancelledError(RuntimeError):
    """Raised when a JD generation job is cancelled and rolled back by the user."""


class JDWorkflowOrchestrator:
    def __init__(
        self,
        session_factory: sessionmaker,
        analyzer: JDAnalyzerService,
        question_generator: ParallelQuestionGenerator,
        queue_manager: JDQueueManager | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.analyzer = analyzer
        self.question_generator = question_generator
        self.queue_manager = queue_manager or JDQueueManager()

    def _is_job_cancelled(self, job_id: str) -> bool:
        if self.queue_manager.is_cancelled(job_id):
            return True
        try:
            with self.session_factory() as session:
                record = session.get(JDGenerationJob, job_id)
                if record is None or record.status == JDJobStatus.CANCELLED.value:
                    return True
        except Exception:
            pass
        return False

    def _ensure_not_cancelled(self, job_id: str) -> None:
        if self._is_job_cancelled(job_id):
            raise JobCancelledError(f"JD job {job_id} was cancelled")

    def _cleanup_job_data(self, job_id: str) -> None:
        self.queue_manager.remove_job(job_id)
        try:
            with self.session_factory() as session:
                session.query(JDSessionSnapshotRecord).filter(
                    JDSessionSnapshotRecord.job_id == job_id
                ).delete(synchronize_session=False)
                record = session.get(JDGenerationJob, job_id)
                if record is not None:
                    session.delete(record)
                session.commit()
        except Exception as exc:
            logger.warning("Cleanup after cancel failed for job %s: %s", job_id, exc)

    def _persist_job_state(
        self,
        job_id: str,
        status: JDJobStatus | str,
        stage: str,
        progress_pct: int,
        error_code: str | None = None,
        error_message: str | None = None,
        result: dict[str, Any] | None = None,
    ) -> None:
        self._ensure_not_cancelled(job_id)
        status_val = status.value if hasattr(status, "value") else str(status)
        if status_val not in (JDJobStatus.FAILED.value, JDJobStatus.COMPLETED.value):
            with self.session_factory() as session:
                existing = session.get(JDGenerationJob, job_id)
                if existing is not None:
                    progress_pct = max(existing.progress_pct, progress_pct)

        # 1. Update fast queue cache
        self.queue_manager.update_job_progress(
            job_id=job_id,
            status=status_val,
            stage=stage,
            progress_pct=progress_pct,
            error=error_message,
            result=result,
        )

        # 2. Update relational database
        try:
            with self.session_factory() as session:
                record = session.get(JDGenerationJob, job_id)
                if record:
                    record.status = status_val
                    record.stage = stage[:255]
                    record.progress_pct = progress_pct
                    record.error_code = error_code
                    record.error_message = error_message
                    session.commit()
        except Exception as exc:
            logger.error("Failed to persist job status to DB: %s", exc)

    async def execute_pipeline(
        self,
        job_id: str,
        user_id: int,
        source_type: str,
        input_data: dict[str, Any],
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        options = options or {}
        duration_minutes = options.get("duration_minutes", 45)
        custom_difficulty = options.get("difficulty")
        language = options.get("language", "vi")

        with self.session_factory() as session:
            record = session.get(JDGenerationJob, job_id)
            existing_jd = record.normalized_jd if record else None
            existing_analysis = record.analysis if record else None
            existing_blueprint = record.blueprint if record else None
            req_payload = dict(record.request_payload or {}) if record else {}
            context_confirmed = bool(req_payload.get("context_confirmed"))
            partial = next((item for item in record.variants if item.variant_id == f"var_{job_id}_1"), None) if record else None
            initial_pools = {
                stage: [ScriptItem(**item) for item in (partial.stage_pools or {}).get(stage, [])]
                for stage in ("warmup", "technical", "closing")
            } if partial else None
            completed_batches = set(req_payload.get("completed_batches", []))

        try:
            # ----------------------------------------------------
            # STAGE 1: INGESTION (Progress 10%)
            # ----------------------------------------------------
            self._persist_job_state(job_id, JDJobStatus.INGESTING, "Đang xử lý nội dung Job Description...", 5)

            normalized_jd: NormalizedJD
            if existing_jd:
                normalized_jd = NormalizedJD(**{field.name: getattr(existing_jd, field.name) for field in fields(NormalizedJD)})
            elif source_type == JDSourceType.file.value:
                filename = input_data.get("filename", "uploaded_jd.txt")
                content = input_data.get("content", b"")
                normalized_jd = FileIngestionService.ingest_file(filename, content)
            elif source_type == JDSourceType.url.value:
                url_str = input_data.get("url", "")
                normalized_jd = await UrlIngestionService.ingest_url(url_str)
            else:
                raw_text = input_data.get("text", "")
                normalized_jd = TextNormalizer.create_normalized_jd(JDSourceType.text, raw_text)

            # Persist Normalized JD
            with self.session_factory() as session:
                norm_rec = NormalizedJDRecord(
                    job_id=job_id,
                    source_type=normalized_jd.source_type,
                    original_filename=normalized_jd.original_filename,
                    original_url=input_data.get("url") or normalized_jd.original_url,
                    checksum=normalized_jd.checksum,
                    raw_content=normalized_jd.raw_content,
                    cleaned_text=normalized_jd.cleaned_text,
                    language=normalized_jd.language,
                    warnings=normalized_jd.warnings,
                )
                if not existing_jd:
                    session.add(norm_rec)
                    session.commit()

            # ----------------------------------------------------
            # STAGE 2: NORMALIZED & CHECKSUM CHECK (Progress 25%)
            # ----------------------------------------------------
            self._persist_job_state(job_id, JDJobStatus.NORMALIZED, "Đã chuẩn hóa và kiểm tra checksum...", 10)

            # ----------------------------------------------------
            # STAGE 3: JD ANALYSIS (Progress 45%)
            # ----------------------------------------------------
            self._persist_job_state(job_id, JDJobStatus.ANALYZING, "Đang phân tích cấu trúc năng lực và bằng chứng từ JD...", 15)
            if existing_analysis:
                analysis_fields = {field.name: getattr(existing_analysis, field.name) for field in fields(JobAnalysis)}
                analysis_fields["evidence"] = [JDEvidence(**item) for item in (existing_analysis.evidence or [])]
                analysis = JobAnalysis(**analysis_fields)
            else:
                analysis = await self.analyzer.analyze(normalized_jd)

            # Persist Job Analysis with full V2 fields
            serialized_evidence = [
                {"id": ev.id, "quote": ev.quote, "section": ev.section}
                for ev in analysis.evidence
            ]
            with self.session_factory() as session:
                analysis_rec = JobAnalysisRecord(
                    job_id=job_id,
                    job_title=analysis.job_title,
                    company_name=analysis.company_name,
                    seniority=analysis.seniority,
                    employment_type=analysis.employment_type,
                    location=analysis.location,
                    responsibilities=analysis.responsibilities,
                    required_skills=analysis.required_skills,
                    preferred_skills=analysis.preferred_skills,
                    technologies=analysis.technologies,
                    domain_knowledge=analysis.domain_knowledge,
                    soft_skills=analysis.soft_skills,
                    technical_signals=analysis.technical_signals,
                    behavioral_signals=analysis.behavioral_signals,
                    confidence_score=analysis.confidence_score,
                    industry=analysis.industry,
                    professional_domain=analysis.professional_domain,
                    domain_confidence=analysis.domain_confidence,
                    constraints=analysis.constraints,
                    evidence=serialized_evidence,
                    analysis_status=analysis.analysis_status,
                    warnings=analysis.warnings,
                    generation_source=analysis.generation_source,
                )
                if not existing_analysis:
                    session.add(analysis_rec)
                    session.commit()

            if not (existing_analysis and context_confirmed):
                review_result = {
                    "job_id": job_id,
                    "role": analysis.job_title,
                    "seniority": analysis.seniority,
                    "industry": analysis.industry,
                    "professional_domain": analysis.professional_domain,
                    "company_name": analysis.company_name or "",
                    "warnings": list(analysis.warnings or []),
                    "context": {
                        "role_title": analysis.job_title,
                        "seniority": analysis.seniority,
                        "industry": analysis.industry,
                        "professional_domain": analysis.professional_domain,
                        "domain_confidence": analysis.domain_confidence,
                        "responsibilities": analysis.responsibilities,
                        "required_skills": analysis.required_skills,
                        "evidence": serialized_evidence,
                        "analysis_status": "needs_review",
                        "warnings": list(analysis.warnings or []),
                    },
                }
                self._persist_job_state(
                    job_id,
                    "needs_review",
                    "Vui lòng kiểm tra và xác nhận vai trò phỏng vấn trước khi tạo câu hỏi",
                    15,
                    result=review_result,
                )
                return review_result

            # ----------------------------------------------------
            # STAGE 4: BLUEPRINT PLANNING (Progress 65%)
            # ----------------------------------------------------
            self._persist_job_state(job_id, JDJobStatus.PLANNING, "Đang lập Interview Blueprint theo 3 chặng phỏng vấn...", 18)
            if existing_blueprint:
                blueprint_fields = {field.name: getattr(existing_blueprint, field.name) for field in fields(InterviewBlueprint) if field.name != "industry"}
                blueprint_fields["sections"] = [BlueprintSection(**item) for item in existing_blueprint.sections]
                blueprint = InterviewBlueprint(**blueprint_fields, industry=analysis.industry)
            else:
                blueprint: InterviewBlueprint = InterviewPlannerService.build_blueprint(
                    analysis=analysis,
                    total_duration_minutes=duration_minutes,
                    target_difficulty=custom_difficulty,
                )

            # Persist Blueprint
            with self.session_factory() as session:
                bp_rec = InterviewBlueprintRecord(
                    job_id=job_id,
                    target_role=blueprint.target_role,
                    seniority=blueprint.seniority,
                    total_duration_minutes=blueprint.total_duration_minutes,
                    target_difficulty=blueprint.target_difficulty,
                    objectives=blueprint.objectives,
                    competencies=blueprint.competencies,
                    sections=[
                        {
                            "section_type": s.section_type,
                            "allocated_minutes": s.allocated_minutes,
                            "target_competencies": s.target_competencies,
                            "question_count": s.question_count,
                            "objective": s.objective,
                        }
                        for s in blueprint.sections
                    ],
                    scoring_dimensions=blueprint.scoring_dimensions,
                )
                if not existing_blueprint:
                    session.add(bp_rec)
                    session.commit()

            # ----------------------------------------------------
            # STAGE 5: QUESTION GENERATION & VARIANTS (Progress 85%)
            # ----------------------------------------------------
            self._persist_job_state(job_id, JDJobStatus.GENERATING, "Đang sinh các biến thể bộ đề phỏng vấn...", 20)
            last_db_save_ts = 0.0
            last_db_save_count = 0

            async def save_batch(variant_number: int, stage: str, batch_index: int, pools: dict[str, list[ScriptItem]]) -> None:
                nonlocal last_db_save_ts, last_db_save_count
                self._ensure_not_cancelled(job_id)
                count = sum(len(items) for items in pools.values())
                target = {"warmup": 5, "technical": 15, "closing": 5}[stage]
                batch_done = len(pools[stage]) >= min(target, (batch_index + 1) * 5)
                now_ts = time.monotonic()
                # Throttle sync DB commits during parallel streaming (always flush on batch completion or every 1.2s)
                if not batch_done and count < 25 and (now_ts - last_db_save_ts) < 1.2 and (count - last_db_save_count) < 5:
                    progress = 20 + 3 * min(25, count)
                    self.queue_manager.update_job_progress(
                        job_id=job_id,
                        status=JDJobStatus.GENERATING.value,
                        stage=f"Đã tạo {count}/25 câu hỏi ({stage})",
                        progress_pct=progress,
                    )
                    return

                last_db_save_ts = now_ts
                last_db_save_count = count
                variant_id = f"var_{job_id}_{variant_number}"
                snapshot = {key: [QuestionAggregator.serialize_item(item) for item in items] for key, items in pools.items()}
                with self.session_factory() as session:
                    job_record = session.get(JDGenerationJob, job_id)
                    if job_record is None or job_record.status == JDJobStatus.CANCELLED.value:
                        raise JobCancelledError(f"JD job {job_id} was cancelled")
                    record = session.query(JDScriptVariantRecord).filter_by(variant_id=variant_id).first()
                    if record is None:
                        record = JDScriptVariantRecord(job_id=job_id, variant_id=variant_id, schema_version=2, context_version=1, status="draft", quality_score=0, warnings=[], stage_pools=snapshot)
                        session.add(record)
                    else:
                        record.stage_pools = snapshot
                    payload = dict(job_record.request_payload or {})
                    batch_ids = set(payload.get("completed_batches", []))
                    if batch_done:
                        batch_ids.add(f"{stage}:{batch_index}")
                    payload["completed_batches"] = sorted(batch_ids)
                    job_record.request_payload = payload
                    session.commit()
                progress = 20 + 3 * min(25, count)
                logger.info("JD job %s saved question %d/25 (%s batch %d)", job_id, count, stage, batch_index)
                self._persist_job_state(job_id, JDJobStatus.GENERATING, f"Đã tạo {count}/25 câu hỏi ({stage})", progress)

            async def report_rate_limit(stage: str, wait_seconds: int) -> None:
                with self.session_factory() as session:
                    record = session.get(JDGenerationJob, job_id)
                    progress = record.progress_pct if record else 85
                self._persist_job_state(job_id, JDJobStatus.GENERATING, f"AI giới hạn tốc độ ở chặng {stage}; chờ {wait_seconds}s rồi thử lại...", progress)

            variants: list[JDScriptVariantV2] = await self.question_generator.generate_script_variants(
                job_id=job_id,
                blueprint=blueprint,
                analysis=analysis,
                language=language,
                num_variants=1,
                on_batch=save_batch,
                on_rate_limit=report_rate_limit,
                initial_pools=initial_pools,
                completed_batches=completed_batches,
            )

            # ----------------------------------------------------
            # STAGE 6: AGGREGATE & VALIDATE (Progress 95%)
            # ----------------------------------------------------
            self._persist_job_state(job_id, JDJobStatus.VALIDATING, "Đang kiểm định chất lượng bộ đề theo chuẩn fail-closed...", 95)

            # Select the best validated variant, or fallback to the first draft
            selected_variant = next((v for v in variants if v.status == "validated"), variants[0] if variants else None)

            all_warnings: list[str] = list(analysis.warnings or [])
            if selected_variant:
                all_warnings.extend(selected_variant.warnings or [])
            all_warnings = list(dict.fromkeys(all_warnings))

            # Persist all variants
            with self.session_factory() as session:
                for var in variants:
                    partial = session.query(JDScriptVariantRecord).filter_by(variant_id=f"var_{job_id}_{1 if var is variants[0] else 2}").first()
                    if partial is not None:
                        session.delete(partial)
                        session.flush()
                    var_rec = JDScriptVariantRecord(
                        job_id=job_id,
                        variant_id=var.variant_id,
                        schema_version=var.schema_version,
                        context_version=var.context_version,
                        status=var.status,
                        stage_pools=var.stage_pools,
                        warnings=var.warnings,
                        quality_score=var.quality_score,
                    )
                    session.add(var_rec)

                # Persist flat script for legacy backward compatibility
                if selected_variant:
                    flat_items: list[dict[str, Any]] = []
                    order_idx = 1
                    for stage_key in ["warmup", "technical", "closing"]:
                        stage_q_list = selected_variant.stage_pools.get(stage_key, [])
                        for q in stage_q_list:
                            item_copy = dict(q)
                            item_copy["order_index"] = order_idx
                            flat_items.append(item_copy)
                            order_idx += 1

                    script_rec = InterviewScriptRecord(
                        job_id=job_id,
                        script_id=f"script_{uuid.uuid4().hex[:12]}",
                        total_questions=len(flat_items),
                        estimated_minutes=blueprint.total_duration_minutes,
                        items=flat_items,
                    )
                    session.add(script_rec)

                session.query(JDScriptVariantRecord).filter(JDScriptVariantRecord.job_id == job_id, JDScriptVariantRecord.variant_id.like(f"var_{job_id}_%")).delete(synchronize_session=False)
                session.commit()

            # ----------------------------------------------------
            # STAGE 7: DECISION (COMPLETED vs NEEDS_REVIEW)
            # ----------------------------------------------------
            has_validated_variant = selected_variant and selected_variant.status == "validated"
            is_ready = (analysis.analysis_status == "ready" and has_validated_variant)

            final_status = JDJobStatus.COMPLETED.value if is_ready else "needs_review"
            final_stage = "Kịch bản phỏng vấn đã sẵn sàng!" if is_ready else "Cần ứng viên xác nhận cấp độ hoặc vai trò phỏng vấn"

            result_payload = {
                "script_id": script_rec.script_id if selected_variant else None,
                "job_id": job_id,
                "role": blueprint.target_role,
                "seniority": blueprint.seniority,
                "industry": analysis.industry,
                "professional_domain": analysis.professional_domain,
                "company_name": analysis.company_name or "",
                "focus_areas": blueprint.competencies or [],
                "total_questions": len(flat_items) if selected_variant else 0,
                "estimated_minutes": blueprint.total_duration_minutes,
                "questions": flat_items if selected_variant else [],
                "warnings": all_warnings,
                "selected_variant_id": selected_variant.variant_id if selected_variant else None,
                "variants": [
                    {
                        "variant_id": v.variant_id,
                        "status": v.status,
                        "quality_score": v.quality_score,
                        "warnings": v.warnings,
                        "stage_pools": v.stage_pools,
                    }
                    for v in variants
                ],
                "context": {
                    "role_title": analysis.job_title,
                    "seniority": analysis.seniority,
                    "industry": analysis.industry,
                    "professional_domain": analysis.professional_domain,
                    "domain_confidence": analysis.domain_confidence,
                    "responsibilities": analysis.responsibilities,
                    "required_skills": analysis.required_skills,
                    "evidence": serialized_evidence,
                    "analysis_status": analysis.analysis_status,
                    "warnings": analysis.warnings,
                },
            }

            self._ensure_not_cancelled(job_id)
            with self.session_factory() as session:
                job_rec = session.get(JDGenerationJob, job_id)
                if job_rec is None:
                    raise JobCancelledError("JD job disappeared before completion")
                job_rec.status = final_status
                job_rec.stage = final_stage
                job_rec.progress_pct = 100
                job_rec.request_payload = None
                job_rec.notification_pending = is_ready
                job_rec.selected_variant_id = selected_variant.variant_id if selected_variant else None
                job_rec.schema_version = 2
                session.commit()

            self.queue_manager.update_job_progress(
                job_id=job_id,
                status=final_status,
                stage=final_stage,
                progress_pct=100,
                result=result_payload,
            )

            return result_payload

        except JobCancelledError:
            logger.info("JD generation cancelled & rolled back for job %s", job_id)
            self._cleanup_job_data(job_id)
            return {}
        except GroqRateLimited:
            raise
        except Exception as exc:
            logger.exception("JD generation failed for job %s", job_id)
            with self.session_factory() as session:
                record = session.get(JDGenerationJob, job_id)
                progress = record.progress_pct if record else 0
                if record:
                    record.request_payload = None
                    session.commit()
            self._persist_job_state(job_id, JDJobStatus.FAILED, "Không thể hoàn tất bộ đề. Xem lỗi chi tiết và thử lại sau.", progress, error_message=str(exc))
            return {}
