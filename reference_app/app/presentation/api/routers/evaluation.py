from __future__ import annotations

from typing import Any
import logging

from fastapi import APIRouter, Depends, HTTPException

from ....application.container import ServiceContainer
from ....domain.errors import NotFoundError
from ..dependencies import (
    ensure_session_owner,
    get_container,
    get_current_user_id,
    get_session,
)
from ..schemas.evaluation import (
    RubricEvaluationOut,
    SessionResultOut,
    SpeechMetricsOut,
    StarAnalysisOut,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/interviews", tags=["evaluations"])


@router.get(
    "/sessions/{session_id}/turns/{turn_id}/evaluation",
    response_model=RubricEvaluationOut,
)
def get_turn_evaluation(
    session_id: int,
    turn_id: int,
    user_id: int = Depends(get_current_user_id),
    session: Any = Depends(get_session),
    container: ServiceContainer = Depends(get_container),
) -> RubricEvaluationOut:
    interview_session = ensure_session_owner(session_id, user_id, session, container)

    turns = container.interview_service.get_turns(session, session_id)
    turn = next((t for t in turns if t.turn_id == turn_id), None)
    if turn is None:
        raise NotFoundError(f"Turn #{turn_id} not found in session #{session_id}")

    turn_eval = container.evaluation_service.get_turn_evaluation(session, turn_id)
    if turn_eval is None:
        raise NotFoundError(f"Evaluation for turn #{turn_id} not found")

    speech_out = None
    if turn and turn.answer_text and container.speech_service is not None:
        metrics = container.speech_service.analyze_answer(
            turn.answer_text, duration_seconds=turn.duration_seconds,
        )
        speech_out = SpeechMetricsOut(
            wpm=metrics.wpm_metrics.wpm,
            pause_duration=metrics.wpm_metrics.pause_duration,
            filler_count=metrics.wpm_metrics.filler_count,
            filler_words=list(metrics.wpm_metrics.filler_words),
            pace_assessment=metrics.pace_assessment,
            tips=list(metrics.tips),
        )

    return RubricEvaluationOut(
        turn_id=turn_eval.turn_id,
        clarity_score=turn_eval.rubric.clarity,
        structure_score=turn_eval.rubric.structure,
        evidence_score=turn_eval.rubric.evidence,
        overall_score=turn_eval.rubric.overall,
        star_analysis=StarAnalysisOut(
            situation=turn_eval.star.situation if turn_eval.star else False,
            task=turn_eval.star.task if turn_eval.star else False,
            action=turn_eval.star.action if turn_eval.star else False,
            result=turn_eval.star.result if turn_eval.star else False,
            completeness_percentage=turn_eval.star.completeness_percentage if turn_eval.star else 0.0,
        ) if turn_eval.star else None,
        feedback=turn_eval.feedback.feedback_summary if turn_eval.feedback else "",
        sample_better_answer=turn_eval.feedback.sample_better_answer if turn_eval.feedback else "",
        speech_metrics=speech_out,
    )


@router.post("/sessions/{session_id}/evaluations/retry")
def retry_missing_evaluations(
    session_id: int,
    user_id: int = Depends(get_current_user_id),
    session: Any = Depends(get_session),
    container: ServiceContainer = Depends(get_container),
) -> dict[str, int]:
    from sqlalchemy import text
    from ....application.evaluation.commands import EvaluateTurnCommand
    from ....infrastructure.persistence.models.enums import SessionStatus
    from ....infrastructure.persistence.models.session import AnswerEvaluation, InterviewTurn
    from ....infrastructure.persistence.models.session_plan import InterviewFlowState

    interview = ensure_session_owner(session_id, user_id, session, container)
    if interview.status != SessionStatus.completed:
        raise HTTPException(status_code=409, detail="Chỉ có thể chấm bù sau khi kết thúc phỏng vấn")
    flow = session.get(InterviewFlowState, session_id)
    if flow and flow.snapshot.get("scoring_version") == 2:
        from ....application.voice.group_evaluation import score_pending_groups
        from ....infrastructure.llm.jev_group_adapter import JevGroupJudge, LLMGroupJudgeFallback
        judge = JevGroupJudge(container.settings.jev_api_key, container.settings.jev_api_url, container.settings.jev_model)
        fallback = LLMGroupJudgeFallback(container.llm_voice_adapter)
        retried = score_pending_groups(container.session_factory, session_id, judge, fallback_judge=fallback)
        session.expire_all()
        return {"retried_turns": retried}
    if session.bind.dialect.name == "postgresql":
        locked = session.execute(text("SELECT pg_try_advisory_xact_lock(:id)"), {"id": session_id}).scalar()
        if not locked:
            raise HTTPException(status_code=409, detail="Phiên này đang được chấm, vui lòng thử lại sau")

    flow = session.get(InterviewFlowState, session_id)
    if not flow:
        raise HTTPException(status_code=400, detail="Không tìm thấy dữ liệu câu hỏi để chấm bù")
    turns = {turn.turn_number: turn for turn in session.query(InterviewTurn).filter_by(session_id=session_id)}
    retry_count = 0
    for item in (flow.snapshot or {}).get("items", []):
        if item.get("stage") != "technical":
            continue
        answers = item.get("answers", [])
        for index, answer in enumerate(answers):
            turn = turns.get(answer.get("turn_id"))
            if not turn or not (turn.transcribed_text or "").strip() or not (turn.message_text or "").strip():
                continue
            if session.query(AnswerEvaluation).filter_by(turn_id=turn.turn_id).first():
                continue
            try:
                container.evaluation_service.evaluate_turn(session, EvaluateTurnCommand(
                    session_id=session_id, turn_id=turn.turn_id,
                    question_text=turn.message_text.strip(), answer_text=turn.transcribed_text.strip(),
                    role_name=interview.role.role_name if interview.role else "Ứng viên",
                    level=getattr(interview.experience_level, "value", "junior"),
                    language=getattr(interview.language, "value", "vi"),
                    question_type=item.get("type", "technical"),
                    reference_question=item.get("question"),
                    expected_signals=tuple(item.get("signals", [])[:6]),
                    previous_answers=tuple(str(previous.get("text", ""))[:400] for previous in answers[max(0, index - 3):index]),
                ))
                retry_count += 1
            except Exception:
                session.rollback()
                logger.exception("Failed retrying evaluation for session %s turn %s", session_id, turn.turn_id)
                raise HTTPException(status_code=503, detail="Chấm điểm chưa thành công; vui lòng thử lại sau")
    if retry_count:
        container.evaluation_service.refresh_session_score(session, session_id)
    return {"retried_turns": retry_count}


@router.get(
    "/sessions/{session_id}/result",
    response_model=SessionResultOut,
)
def get_session_result(
    session_id: int,
    user_id: int = Depends(get_current_user_id),
    session: Any = Depends(get_session),
    container: ServiceContainer = Depends(get_container),
) -> SessionResultOut:
    ensure_session_owner(session_id, user_id, session, container)
    result = container.analytics_service.get_session_result(session, user_id, session_id)
    evaluations = []
    for turn in result.turns:
        if any(score is None for score in (
            turn.overall_score, turn.clarity_score, turn.logic_score, turn.example_score,
        )):
            continue
        star = turn.star_analysis
        evaluations.append(RubricEvaluationOut(
            turn_id=turn.turn_id,
            clarity_score=turn.clarity_score,
            structure_score=turn.logic_score,
            evidence_score=turn.example_score,
            overall_score=turn.overall_score,
            star_analysis=StarAnalysisOut(
                **star, completeness_percentage=25.0 * sum(star.values()),
            ) if star is not None else None,
            feedback=turn.feedback_text or "",
            sample_better_answer=turn.ideal_answer or "",
            speech_metrics=None,
        ))
    return SessionResultOut(
        session_id=session_id,
        candidate_id=user_id,
        avg_clarity=result.clarity_score,
        avg_structure=result.structure_score,
        avg_evidence=result.evidence_score,
        avg_overall=result.total_score,
        total_score=result.total_score,
        readiness_badge=result.readiness_badge,
        pace_rating=result.pace_rating,
        star_analysis=result.star_analysis,
        evaluation_status=result.evaluation_status,
        evaluated_turns=result.evaluated_turns,
        eligible_turns=result.eligible_turns,
        total_turns=len(result.turns),
        performance_rating=result.performance_rating,
        evaluations=evaluations,
    )
