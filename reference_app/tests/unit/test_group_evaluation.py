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

