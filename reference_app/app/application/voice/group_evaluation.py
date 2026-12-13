from __future__ import annotations

import logging
from decimal import Decimal

from sqlalchemy import text

logger = logging.getLogger(__name__)
_COMPLETE = {"completed_covered", "completed_unresolved", "skipped_with_reason"}


def score_pending_groups(session_factory, session_id: int, judge, fallback_judge=None) -> int:
    from ...infrastructure.persistence.models.session import InterviewSession, InterviewTurn
    from ...infrastructure.persistence.models.session_plan import InterviewFlowState, InterviewQuestionGroupScore
    from ...infrastructure.persistence.models.enums import SessionStatus

    db = session_factory()
    try:
        if db.bind.dialect.name == "postgresql":
            if not db.execute(text("SELECT pg_try_advisory_xact_lock(:id)"), {"id": session_id}).scalar():
                return 0
        flow_row = db.get(InterviewFlowState, session_id)
        if not flow_row or flow_row.snapshot.get("scoring_version") != 2:
            return 0
        flow = flow_row.snapshot
        interview = db.get(InterviewSession, session_id)
        turns = {turn.turn_number: turn for turn in db.query(InterviewTurn).filter_by(session_id=session_id)}
        existing = {row.question_key for row in db.query(InterviewQuestionGroupScore).filter_by(session_id=session_id)}
        scored = 0
        for item in flow["items"]:
            key = item["id"]
            if key in existing or item["status"] not in _COMPLETE:
                continue
            dialogue = []
            for answer in item.get("answers", []):
                turn = turns.get(answer.get("turn_id"))
                if turn and (turn.transcribed_text or "").strip():
                    dialogue.extend([
                        {"role": "interviewer", "text": turn.message_text or ""},
                        {"role": "candidate", "text": turn.transcribed_text},
                    ])
            if dialogue:
                judgment = None
                lang = getattr(interview.language, "value", "vi") if interview else "vi"
                if judge is not None:
                    try:
                        judgment = judge.judge(item, dialogue, lang)
                    except Exception:
                        logger.exception("JEV group scoring failed for session %s question %s", session_id, key)
                if judgment is None and fallback_judge is not None:
                    try:
                        judgment = fallback_judge.judge(item, dialogue, lang)
                        logger.warning("Used fallback LLM group judge for session %s question %s", session_id, key)
                    except Exception:
                        logger.exception("Fallback LLM group scoring failed for session %s question %s", session_id, key)
                if judgment is None:
                    continue
                values = (judgment.score, judgment.clarity, judgment.structure, judgment.evidence, judgment.feedback)
            elif not item.get("answers") and item["status"] == "skipped_with_reason":
                values = (0.0, 0.0, 0.0, 0.0, "not_asked")
            elif interview and interview.status == SessionStatus.completed:
                logger.info("No persisted dialogue for completed session %s question %s; scoring 0 (empty_or_rude)", session_id, key)
                values = (0.0, 0.0, 0.0, 0.0, "empty_or_rude")
            else:
                logger.warning("No persisted dialogue for session %s question %s; leaving score pending", session_id, key)
                continue
            db.add(InterviewQuestionGroupScore(
                session_id=session_id, question_key=key, score=values[0], clarity=values[1],
                structure=values[2], evidence=values[3], feedback=values[4],
            ))
            db.flush()
            existing.add(key)
            scored += 1
        if interview and interview.status == SessionStatus.completed:
            for item in flow["items"]:
                if item["id"] not in existing and item["status"] == "not_asked":
                    db.add(InterviewQuestionGroupScore(
                        session_id=session_id, question_key=item["id"], score=0, clarity=0,
                        structure=0, evidence=0, feedback="not_asked",
                    ))
                    existing.add(item["id"])
                    scored += 1
            db.flush()
            if len(existing) == len(flow["items"]) and existing:
                scores = db.query(InterviewQuestionGroupScore).filter_by(session_id=session_id).all()
                interview.total_score = Decimal(str(round(sum(row.score for row in scores) / len(flow["items"]), 2)))
            else:
                interview.total_score = None
        db.commit()
        return scored
    finally:
        db.close()

