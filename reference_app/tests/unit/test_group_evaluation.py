from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.application.voice.group_evaluation import score_pending_groups
from app.infrastructure.persistence.models.enums import SessionStatus, TurnSpeaker
from app.infrastructure.persistence.models.session import InterviewSession, InterviewTurn
from app.infrastructure.persistence.models.session_plan import InterviewFlowState, InterviewQuestionGroupScore
from app.infrastructure.orm import Base


class Judge:
    def __init__(self):
        self.calls = []
        self.fail = False

    def judge(self, item, dialogue, language):
        self.calls.append((item, dialogue))
        if self.fail:
            raise TimeoutError("JEV unavailable")
        return SimpleNamespace(score=8, clarity=7, structure=7, evidence=8, feedback="substantive")


def test_group_scoring_retry_and_unasked_use_planned_denominator():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[InterviewSession.__table__, InterviewTurn.__table__,
        InterviewFlowState.__table__, InterviewQuestionGroupScore.__table__])
    factory = sessionmaker(bind=engine)
    items = [{"id": f"q{index}", "stage": "technical", "question": f"Question {index}",
              "status": "completed_covered" if index == 0 else "not_asked",
              "answers": [{"turn_id": 1}, {"turn_id": 2}] if index == 0 else []}
             for index in range(18)]
    with factory.begin() as db:
        db.add(InterviewSession(session_id=1, candidate_id=1, status=SessionStatus.completed))
        db.add(InterviewFlowState(session_id=1, snapshot={"scoring_version": 2, "items": items}))
        db.add_all([
            InterviewTurn(turn_id=1, session_id=1, turn_number=1, speaker=TurnSpeaker.ai,
                          message_text="Root question", transcribed_text="I use Cursor."),
            InterviewTurn(turn_id=2, session_id=1, turn_number=2, speaker=TurnSpeaker.ai,
                          message_text="Why?", transcribed_text="It fits our workflow."),
        ])
    judge = Judge()
    judge.fail = True
    assert score_pending_groups(factory, 1, judge) == 17
    with factory() as db:
        assert db.get(InterviewSession, 1).total_score is None
    judge.fail = False
    assert score_pending_groups(factory, 1, judge) == 1
    assert score_pending_groups(factory, 1, judge) == 0
    assert [entry["text"] for entry in judge.calls[-1][1]] == [
        "Root question", "I use Cursor.", "Why?", "It fits our workflow."]
    with factory() as db:
        assert db.query(InterviewQuestionGroupScore).filter_by(session_id=1).count() == 18
        assert float(db.get(InterviewSession, 1).total_score) == round(8 / 18, 2)


def test_group_scoring_fallback_and_empty_dialogue_on_early_stop():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[InterviewSession.__table__, InterviewTurn.__table__,
        InterviewFlowState.__table__, InterviewQuestionGroupScore.__table__])
    factory = sessionmaker(bind=engine)
    items = [
        {"id": "q0", "stage": "technical", "question": "Q0", "status": "completed_covered", "answers": [{"turn_id": 1}]},
        {"id": "q1", "stage": "technical", "question": "Q1", "status": "completed_unresolved", "answers": [{"turn_id": 2}]},
        {"id": "q2", "stage": "technical", "question": "Q2", "status": "not_asked", "answers": []},
    ]
    with factory.begin() as db:
        db.add(InterviewSession(session_id=1, candidate_id=1, status=SessionStatus.completed))
        db.add(InterviewFlowState(session_id=1, snapshot={"scoring_version": 2, "items": items}))
        db.add_all([
            InterviewTurn(turn_id=1, session_id=1, turn_number=1, speaker=TurnSpeaker.ai,
                          message_text="Q0", transcribed_text="Detailed answer with Redis and indexes."),
            InterviewTurn(turn_id=2, session_id=1, turn_number=2, speaker=TurnSpeaker.ai,
                          message_text="Q1", transcribed_text=""),
        ])
    primary = Judge()
    primary.fail = True
    fallback = Judge()
    assert score_pending_groups(factory, 1, primary, fallback_judge=fallback) == 3
    with factory() as db:
        rows = {r.question_key: r for r in db.query(InterviewQuestionGroupScore).filter_by(session_id=1).all()}
        assert rows["q0"].score == 8
        assert rows["q1"].score == 0 and rows["q1"].feedback == "empty_or_rude"
        assert rows["q2"].score == 0 and rows["q2"].feedback == "not_asked"
        assert float(db.get(InterviewSession, 1).total_score) == round(8 / 3, 2)


def test_jev_group_judge_uses_10_criteria_and_scales_to_10():
    from app.infrastructure.llm.jev_group_adapter import JevGroupJudge, _CRITERIA

    assert len(_CRITERIA) == 10
    judge = JevGroupJudge("jev_test_1234567890abcdef", "https://api.typesafe.ai/v1/systemone", "jev-latest")
    judge.client._post = lambda payload: {
        "answers": {
            "quality": {"type": "score", "score": 6.3, "confidence": 0.25},
            "clarity": {"type": "score", "score": 7.2, "confidence": 0.30},
            "structure": {"type": "score", "score": 5.4, "confidence": 0.28},
            "evidence": {"type": "score", "score": 9.0, "confidence": 0.45},
            "response_kind": {"type": "choice", "choice": "substantive", "confidence": 0.8},
        }
    }
    res = judge.judge({"question": "Q"}, [{"role": "candidate", "text": "A"}], "vi")
    assert res.score == 7.0
    assert res.clarity == 8.0
    assert res.structure == 6.0
    assert res.evidence == 10.0
    assert res.feedback == "substantive"

